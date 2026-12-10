from dataclasses import dataclass, field

from replanner.core.facts import BomChange, Breakdown, HeardFact, QualityHold, SupplierDelay, YieldDrop
from replanner.core.factory import BomLine, Factory

VAGUE_EXTRA_DAYS = 0.5
TEST_STATION = "S5"
BASE_SCRAP, TEST_SCRAP = 0.005, 0.01


@dataclass(frozen=True)
class Order:
    id: str
    product: str
    qty: int
    due: int
    penalty: float
    rush: bool
    received_day: int
    done: dict[str, int]


@dataclass(frozen=True)
class OpenPurchase:
    id: str
    material: str
    supplier: str
    qty: int
    ordered_day: int
    promised: int
    expected: int
    overdue: bool = False


@dataclass
class Probe:
    capacity: dict[str, float]
    arrived: set[str]
    holds: dict[str, int]


@dataclass
class Outlook:
    factory: Factory
    today: int
    last_day: int
    orders: list[Order]
    stock: dict[str, float]
    purchases: list[OpenPurchase]
    last_product: dict[str, str | None]
    station_status: dict[str, str]
    capacity: dict[tuple[str, int], float]
    facts: list = field(default_factory=list)
    surprises: list[str] = field(default_factory=list)

    def days(self) -> range:
        return range(self.today, self.last_day + 1)

    def scrap(self, station: str, product: str, day: int) -> float:
        rate = TEST_SCRAP if station == TEST_STATION else BASE_SCRAP
        for f in self.facts:
            if isinstance(f, YieldDrop) and f.station == station and f.from_day <= day <= f.to_day and f.product in (None, product):
                rate = max(rate, f.scrap)
        return rate

    def bom(self, product: str, day: int) -> list[BomLine]:
        lines = list(self.factory.products[product].bom)
        changes = [f for f in self.facts if isinstance(f, BomChange) and f.product == product and f.effective_day <= day]
        for change in sorted(changes, key=lambda c: c.effective_day):
            old = next((l for l in lines if l.material == change.remove_material), None)
            if old is None:
                continue
            lines = [l for l in lines if l.material != change.remove_material]
            lines.append(BomLine(change.add_material, change.qty_per_unit, old.station))
        return lines


def read_probe(result: dict) -> Probe:
    holds: dict[str, int] = {}
    for h in result.get("holds", []):
        holds[h["material"]] = holds.get(h["material"], 0) + h["qty"]
    return Probe(
        capacity={s: float(c["capacity"]) for s, c in result["capacity_used"].items()},
        arrived={a["po"] for a in result.get("arrivals", [])},
        holds=holds,
    )


def shifted_arrival(promised: int, ordered_day: int, supplier: str, heard: list[HeardFact]) -> int:
    arrival = promised
    for h in heard:
        f = h.fact
        if not isinstance(f, SupplierDelay) or f.supplier != supplier or ordered_day >= h.heard_day:
            continue
        if f.arrival_from <= arrival and (f.arrival_to is None or arrival <= f.arrival_to):
            arrival += f.delay_days
    return arrival


def breakdown_loss(f: Breakdown, day: int) -> float:
    days = f.days if f.firm or f.days == 0 else f.days + VAGUE_EXTRA_DAYS
    share = min(1.0, max(0.0, f.from_day + days - day)) if day >= f.from_day else 0.0
    return share * f.loss_share


def expected_capacity(factory: Factory, facts: list, today: int, last_day: int, status: dict, probe: Probe | None):
    capacity, surprises = {}, []
    for sid, station in factory.stations.items():
        for day in range(today, last_day + 1):
            losses = [breakdown_loss(f, day) for f in facts if isinstance(f, Breakdown) and f.station == sid]
            capacity[sid, day] = station.capacity * (1 - min(1.0, sum(losses)))
        believed = capacity[sid, today]
        actual = probe.capacity.get(sid, believed) if probe else believed
        if probe is None and status.get(sid) == "DOWN":
            actual = 0
        capacity[sid, today] = actual
        if status.get(sid, "UP") == "UP" and believed < station.capacity:
            surprises.append(f"{sid} is running again earlier than the message said")
            for day in range(today + 1, last_day + 1):
                active = [f for f in facts if isinstance(f, Breakdown) and f.station == sid and f.from_day > today]
                capacity[sid, day] = station.capacity * (1 - min(1.0, sum(breakdown_loss(f, day) for f in active)))
        elif actual < believed:
            surprises.append(f"{sid} has less capacity today than expected ({actual:.0f} of {station.capacity:.0f} min)")
            if today + 1 <= last_day and capacity[sid, today + 1] == station.capacity:
                capacity[sid, today + 1] = station.capacity - (station.capacity - actual) / 2
    return capacity, surprises


def build(factory: Factory, briefing: dict, heard: list[HeardFact], probe: Probe | None = None) -> Outlook:
    today, last_day = briefing["day"], briefing["last_day"]
    active = sorted((h for h in heard if h.used), key=lambda h: (h.heard_day, h.message_id))
    facts = [h.fact for h in active]
    status = briefing["station_status"]
    capacity, surprises = expected_capacity(factory, facts, today, last_day, status, probe)

    orders = [
        Order(o["id"], o["product"], o["qty"], o["due"], o["penalty_per_day"], o["rush"], o["received_day"], dict(o["wip"]))
        for o in briefing["orders"]
    ]
    stock = {m: float(briefing["stock"].get(m, 0)) for m in factory.materials}
    purchases = []
    for p in briefing["purchase_orders"]:
        expected = shifted_arrival(p["promised_arrival"], p["ordered_day"], p["supplier"], active)
        arrived = p["id"] in probe.arrived if probe else expected <= today
        if arrived:
            stock[p["material"]] += p["qty"]
            continue
        overdue = expected <= today
        if overdue:
            surprises.append(f"{p['id']} ({p['qty']} {p['material']}) was expected by day {expected} and has not arrived")
            expected = today + 1
        purchases.append(
            OpenPurchase(p["id"], p["material"], p["supplier"], p["qty"], p["ordered_day"], p["promised_arrival"], expected, overdue)
        )
    if probe:
        holds = probe.holds
    else:
        holds = {}
        for f in facts:
            if isinstance(f, QualityHold) and f.day == today:
                holds[f.material] = holds.get(f.material, 0) + f.qty
    for material, qty in holds.items():
        stock[material] = max(0.0, stock[material] - qty)
    for f in facts:
        if isinstance(f, QualityHold) and f.day > today:
            stock[f.material] = max(0.0, stock[f.material] - f.qty)

    return Outlook(
        factory=factory,
        today=today,
        last_day=last_day,
        orders=orders,
        stock=stock,
        purchases=purchases,
        last_product=dict(briefing["last_product_on_station"]),
        station_status=dict(status),
        capacity=capacity,
        facts=facts,
        surprises=surprises,
    )
