import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Station:
    id: str
    name: str
    capacity: float
    setup: float


@dataclass(frozen=True)
class BomLine:
    material: str
    qty: float
    station: str


@dataclass(frozen=True)
class Product:
    id: str
    name: str
    route: tuple[str, ...]
    minutes: dict[str, float]
    bom: tuple[BomLine, ...]


@dataclass(frozen=True)
class SupplierOption:
    supplier: str
    lead_days: int
    moq: int
    multiple: int
    price_factor: float

    def round_up(self, qty: float) -> int:
        return int(math.ceil(max(qty, self.moq) / self.multiple) * self.multiple)


@dataclass(frozen=True)
class Material:
    id: str
    name: str
    unit_cost: float
    options: tuple[SupplierOption, ...]

    def option(self, supplier: str) -> SupplierOption | None:
        return next((o for o in self.options if o.supplier == supplier), None)

    @property
    def fastest(self) -> SupplierOption:
        return min(self.options, key=lambda o: o.lead_days)

    @property
    def cheapest(self) -> SupplierOption:
        return min(self.options, key=lambda o: o.price_factor)


@dataclass(frozen=True)
class Factory:
    stations: dict[str, Station]
    products: dict[str, Product]
    materials: dict[str, Material]
    suppliers: dict[str, str]
    overtime_max: int
    overtime_cost: float
    expedite_lead: int
    expedite_factor: float
    holding_rate: float
    calendar: dict[int, str]

    @classmethod
    def from_master(cls, master: dict) -> "Factory":
        stations = {
            sid: Station(sid, s["name"], s["capacity_min_per_day"], s["setup_min"])
            for sid, s in sorted(master["stations"].items())
        }
        products = {}
        for pid, p in master["products"].items():
            minutes = dict(sorted(p["routing_min_per_unit"].items()))
            bom = tuple(BomLine(l["material"], l["qty"], l["station"]) for l in p["bom"])
            products[pid] = Product(pid, p["name"], tuple(minutes), minutes, bom)
        materials = {}
        for mid, m in master["materials"].items():
            options = tuple(
                SupplierOption(o["supplier"], o["lead_days"], o["moq"], o["order_multiple"], o["price_factor"])
                for o in m["supplier_options"]
            )
            materials[mid] = Material(mid, m["name"], m["unit_cost"], options)
        return cls(
            stations=stations,
            products=products,
            materials=materials,
            suppliers=dict(master["suppliers"]),
            overtime_max=int(master["overtime"]["max_min_per_station_per_day"]),
            overtime_cost=float(master["overtime"]["cost_per_min"]),
            expedite_lead=int(master["expedite"]["lead_days"]),
            expedite_factor=float(master["expedite"]["price_factor"]),
            holding_rate=float(master["costs"]["holding_rate_per_day"]),
            calendar={int(d): text for d, text in master.get("calendar", {}).items()},
        )

    def date_of(self, day: int) -> str:
        return self.calendar.get(day, "")

    def expedite_premium(self, material: str, supplier: str, qty: int) -> float:
        m = self.materials[material]
        option = m.option(supplier)
        return qty * m.unit_cost * option.price_factor * (self.expedite_factor - 1)

    def purchase_value(self, material: str, supplier: str, qty: int) -> float:
        m = self.materials[material]
        return qty * m.unit_cost * m.option(supplier).price_factor
