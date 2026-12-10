from dataclasses import asdict, dataclass

from replanner.core.optimiser import Plan
from replanner.core.outlook import Outlook


@dataclass
class ApprovalLimits:
    expedite_rm: float = 1500
    overtime_rm: float = 500
    spend_rm: float = 150_000


@dataclass
class Decision:
    kind: str
    key: str
    title: str
    detail: str
    amount: float = 0.0

    def as_dict(self) -> dict:
        return asdict(self)


def rescued_orders(outlook: Outlook, plan: Plan, material: str) -> list[str]:
    names = []
    for i, o in enumerate(outlook.orders):
        uses = {line.material for line in outlook.bom(o.product, outlook.today)} | {line.material for line in outlook.bom(o.product, outlook.last_day)}
        first = outlook.factory.products[o.product].route[0]
        if material in uses and o.done[outlook.factory.products[o.product].route[-1]] < o.qty and (o.due - outlook.today <= 8 or o.done[first] > 0):
            names.append((o.due, o.id))
    return [name for _, name in sorted(names)[:4]]


def plan_decisions(outlook: Outlook, plan: Plan, limits: ApprovalLimits, blocked: set[str] | None = None) -> list[Decision]:
    out = []
    factory = outlook.factory
    for p in plan.purchases:
        if not p.expedite:
            continue
        premium = factory.expedite_premium(p.material, p.supplier, p.qty)
        if premium < limits.expedite_rm:
            continue
        orders = rescued_orders(outlook, plan, p.material)
        out.append(
            Decision(
                "expedite",
                f"expedite:{plan.day}:{p.material}",
                f"Expedite {p.qty} {p.material} for RM {premium:,.0f} extra",
                f"Arrives day {p.arrival} instead of day {plan.day + factory.materials[p.material].option(p.supplier).lead_days}. Orders waiting for it: {', '.join(orders) or 'none named'}.",
                premium,
            )
        )
    overtime = sum(plan.overtime.values()) * factory.overtime_cost
    if overtime >= limits.overtime_rm:
        where = ", ".join(f"{s} {m} min" for s, m in plan.overtime.items())
        out.append(Decision("overtime", f"overtime:{plan.day}", f"Overtime today for RM {overtime:,.0f}", f"{where}.", overtime))
    spend = sum(factory.purchase_value(p.material, p.supplier, p.qty) for p in plan.purchases)
    if spend >= limits.spend_rm and "stock_ahead" not in (blocked or ()):
        biggest = sorted(plan.purchases, key=lambda p: -factory.purchase_value(p.material, p.supplier, p.qty))[:3]
        names = ", ".join(f"{p.qty} {p.material}" for p in biggest)
        out.append(
            Decision(
                "spend",
                f"spend:{plan.day}",
                f"Buy RM {spend:,.0f} of material today",
                f"The biggest are {names}. Without approval only what open orders need is bought, with nothing for expected new orders.",
                spend,
            )
        )
    return out


def blocked_by(decisions: list[dict]) -> set[str]:
    blocked = set()
    for d in decisions:
        if d["kind"] == "expedite":
            blocked.add(d["key"].split(":")[-1])
        elif d["kind"] == "overtime":
            blocked.add("overtime")
        elif d["kind"] == "spend":
            blocked.add("stock_ahead")
    return blocked
