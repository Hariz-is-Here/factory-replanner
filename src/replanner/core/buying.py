from dataclasses import dataclass

from replanner.core.demand import DemandHistory, material_demand
from replanner.core.outlook import Outlook
from replanner.core.twin import Choice, Twin


@dataclass
class BuyingRules:
    service: float = 0.75
    cover_days: int = 4
    scrap_allowance: float = 0.03
    stock_ahead: bool = True


@dataclass
class Purchase:
    material: str
    supplier: str
    qty: int
    expedite: bool
    reason: str
    arrival: int


@dataclass
class MaterialNeed:
    material: str
    known: dict[int, float]
    expected_extra: list[float]
    supply: dict[int, float]


def due_order(outlook: Outlook) -> list[int]:
    return sorted(range(len(outlook.orders)), key=lambda i: (outlook.orders[i].due, -outlook.orders[i].penalty))


def known_needs(outlook: Outlook, sequence: list[int]) -> dict[str, dict[int, float]]:
    ideal = Twin(outlook, unlimited=True).run(Choice(sequence), detail=True)
    needs: dict[str, dict[int, float]] = {m: {} for m in outlook.factory.materials}
    for (material, day), qty in ideal.material_use.items():
        needs[material][day] = needs[material].get(day, 0) + qty
    return needs


def plan_purchases(outlook: Outlook, history: DemandHistory, rules: BuyingRules) -> tuple[list[Purchase], dict[str, MaterialNeed]]:
    factory = outlook.factory
    longest = max(o.lead_days for m in factory.materials.values() for o in m.options)
    horizon = longest + rules.cover_days + 1
    extra = material_demand(history, outlook, horizon, rules.service)
    if not rules.stock_ahead:
        extra = {m: levels * 0 for m, levels in extra.items()}
    known = known_needs(outlook, due_order(outlook))
    purchases, needs = [], {}
    for mid, material in factory.materials.items():
        supply = {outlook.today: outlook.stock[mid]}
        for p in outlook.purchases:
            if p.material == mid:
                supply[p.expected] = supply.get(p.expected, 0) + p.qty
        needs[mid] = MaterialNeed(mid, known[mid], extra[mid].tolist(), supply)
        option = material.fastest
        first, last = outlook.today + option.lead_days, outlook.today + option.lead_days + rules.cover_days
        short = 0.0
        for day in range(first, last + 1):
            need = sum(q for d, q in known[mid].items() if d <= day) * (1 + rules.scrap_allowance)
            have = sum(q for d, q in supply.items() if d <= day)
            short = max(short, need + extra[mid][day - outlook.today - 1] - have)
        if short > 0:
            qty = option.round_up(short)
            purchases.append(Purchase(mid, option.supplier, qty, False, "cover", outlook.today + option.lead_days))
    return purchases, needs
