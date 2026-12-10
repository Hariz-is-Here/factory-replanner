from replanner.core.buying import MaterialNeed
from replanner.core.facts import BomChange, Breakdown, HeardFact, QualityHold, SupplierDelay, YieldDrop
from replanner.core.optimiser import Plan
from replanner.core.outlook import Outlook

SHOW_DAYS = 10


def fact_text(fact) -> str:
    if isinstance(fact, Breakdown):
        if fact.days == 0:
            return f"{fact.station} lost time on day {fact.from_day}, already running again"
        how = "stopped" if fact.loss_share >= 1 else f"running at {100 - fact.loss_share * 100:.0f}%"
        return f"{fact.station} {how} from day {fact.from_day} for {'' if fact.firm else 'about '}{fact.days:g} day{'s' if fact.days != 1 else ''}"
    if isinstance(fact, BomChange):
        if fact.remove_material == fact.add_material:
            return f"{fact.product} uses {fact.qty_per_unit:g} {fact.add_material} per unit from day {fact.effective_day}"
        return f"{fact.product} uses {fact.qty_per_unit:g} {fact.add_material} instead of {fact.remove_material} from day {fact.effective_day}"
    if isinstance(fact, SupplierDelay):
        window = f"from day {fact.arrival_from}" + (f" to {fact.arrival_to}" if fact.arrival_to else " on")
        return f"{fact.supplier} deliveries due {window} come {fact.delay_days} days late"
    if isinstance(fact, QualityHold):
        return f"{fact.qty} {fact.material} blocked by QA on day {fact.day}"
    if isinstance(fact, YieldDrop):
        return f"{fact.scrap:.0%} scrap at {fact.station} for {fact.product or 'all products'}, day {fact.from_day} to {fact.to_day}"
    words = {"new_rush": "new rush order", "quantity": "quantity changed", "due_date": "due day changed", "cancelled": "cancelled", "other": "changed"}
    return f"{fact.order_id}: {words[fact.change]}"


def day_list(outlook: Outlook) -> list[int]:
    return [d for d in range(outlook.today, outlook.today + SHOW_DAYS) if d <= outlook.last_day]


def today_runs(outlook: Outlook, plan: Plan, sid: str) -> list[dict]:
    product_of = {o.id: o.product for o in outlook.orders}
    last = outlook.last_product.get(sid)
    rows: list[dict] = []
    for r in plan.runs:
        if r["station"] != sid:
            continue
        if rows and rows[-1]["order"] == r["order"]:
            rows[-1]["qty"] += r["qty"]
            continue
        product = product_of[r["order"]]
        rows.append({"order": r["order"], "product": product, "qty": r["qty"], "changeover": product != last})
        last = product
    return rows


def station_rows(outlook: Outlook, plan: Plan) -> list[dict]:
    rows = []
    for sid, station in outlook.factory.stations.items():
        capacity = [round(outlook.capacity[sid, d]) for d in day_list(outlook)]
        load = [round(plan.forecast.load.get((d, sid), 0)) for d in day_list(outlook)]
        back = next((d for d in outlook.days() if outlook.capacity[sid, d] >= station.capacity), None)
        reasons = [fact_text(f) for f in outlook.facts if isinstance(f, Breakdown) and f.station == sid and f.days > 0 and f.from_day + f.days + 1 > outlook.today]
        full = capacity[0] >= station.capacity
        rows.append(
            {
                "id": sid,
                "name": station.name,
                "status": outlook.station_status.get(sid, "UP"),
                "normal": round(station.capacity),
                "capacity": capacity,
                "load": load,
                "overtime": plan.overtime.get(sid, 0),
                "back_day": None if full else back,
                "reason": "" if full and all(c >= station.capacity for c in capacity) else "; ".join(reasons),
                "runs": today_runs(outlook, plan, sid),
                "last_product": outlook.last_product.get(sid),
            }
        )
    return rows


def why_late(outlook: Outlook, plan: Plan, i: int) -> str:
    waits = plan.forecast.waits.get(i, {})
    factory = outlook.factory
    parts = []
    for name in sorted(waits, key=lambda n: -waits[n]):
        if name in factory.materials:
            arrivals = [p.expected for p in outlook.purchases if p.material == name] + [p.arrival for p in plan.purchases if p.material == name]
            later = [d for d in arrivals if d > outlook.today]
            parts.append(f"waiting for {name}" + (f" (next delivery day {min(later)})" if later else ""))
        elif outlook.capacity[name, outlook.today] < factory.stations[name].capacity:
            parts.append(f"{name} is {outlook.station_status[name].lower()}")
        else:
            parts.append(f"{name} is full")
    if not parts:
        order = outlook.orders[i]
        return "the remaining work does not fit before the due day" if order.due >= outlook.today else "it was already past its due day"
    return " and ".join(parts[:2])


def order_rows(outlook: Outlook, plan: Plan) -> list[dict]:
    rows = []
    planned: dict[str, dict[str, int]] = {}
    for r in plan.runs:
        stations = planned.setdefault(r["order"], {})
        stations[r["station"]] = stations.get(r["station"], 0) + r["qty"]
    for i, o in enumerate(outlook.orders):
        done = plan.forecast.done_day.get(i)
        end = done if done is not None else outlook.last_day + 1
        late = max(0, end - o.due) if o.due <= outlook.last_day or done is None else 0
        risk = "late" if late and o.due <= outlook.last_day else "tight" if done is not None and done == o.due else "ok"
        if done is None and o.due > outlook.last_day:
            risk, late = "ok", 0
        rows.append(
            {
                "id": o.id,
                "product": o.product,
                "qty": o.qty,
                "due": o.due,
                "penalty": o.penalty,
                "rush": o.rush,
                "received_day": o.received_day,
                "progress": [{"station": s, "share": min(1.0, o.done[s] / o.qty) if o.qty else 0} for s in outlook.factory.products[o.product].route],
                "done_day": done,
                "late_days": late,
                "risk": risk,
                "why": why_late(outlook, plan, i) if risk == "late" else "",
                "cost": late * o.penalty if risk == "late" else 0,
                "today": ", ".join(f"{s} {q}" for s, q in planned.get(o.id, {}).items()),
            }
        )
    rank = {"late": 0, "tight": 1, "ok": 2}
    return sorted(rows, key=lambda r: (r["due"], rank[r["risk"]], -r["penalty"]))


def material_rows(outlook: Outlook, plan: Plan, needs: dict[str, MaterialNeed]) -> list[dict]:
    rows = []
    days = day_list(outlook)
    factory = outlook.factory
    for mid, material in factory.materials.items():
        need = needs[mid]
        arrivals: dict[int, float] = {}
        orders = []
        for p in sorted(outlook.purchases, key=lambda p: p.expected):
            if p.material == mid:
                arrivals[p.expected] = arrivals.get(p.expected, 0) + p.qty
                orders.append({"id": p.id, "supplier": p.supplier, "qty": p.qty, "promised": p.promised, "expected": p.expected, "late": p.expected > p.promised})
        stock, have, want, short_day, short_qty = outlook.stock[mid], outlook.stock[mid], 0.0, None, 0.0
        for d in outlook.days():
            have += arrivals.get(d, 0) if d > outlook.today else 0
            want += need.known.get(d, 0)
            if want > have + 0.5:
                short_day = short_day or d
                short_qty = max(short_qty, want - have)
        buys = [
            {"supplier": p.supplier, "qty": p.qty, "expedite": p.expedite, "arrival": p.arrival}
            for p in plan.purchases
            if p.material == mid
        ]
        level, levels = stock, []
        for d in days:
            if d > outlook.today:
                level += arrivals.get(d, 0) + sum(b["qty"] for b in buys if b["arrival"] == d)
            level -= plan.forecast.material_use.get((mid, d), 0)
            levels.append(round(level, 1))
        horizon = min(len(need.expected_extra), len(days)) - 1
        rows.append(
            {
                "id": mid,
                "name": material.name,
                "stock": round(stock, 1),
                "needed": round(sum(need.known.values()), 1),
                "needed_by_day": [round(need.known.get(d, 0), 1) for d in days],
                "new_orders": round(need.expected_extra[horizon], 1) if horizon >= 0 else 0,
                "on_order": orders,
                "short_day": short_day,
                "short_qty": round(short_qty, 1),
                "buys": buys,
                "levels": levels,
                "used_by": sorted(p for p in factory.products if any(l.material == mid for l in outlook.bom(p, outlook.today)) or any(l.material == mid for l in outlook.bom(p, outlook.last_day))),
            }
        )
    return sorted(rows, key=lambda r: (r["short_day"] is None, r["short_day"] or 0, r["id"]))


def changes(outlook: Outlook, rows: list[dict], plan: Plan, new_facts: list[HeardFact], before: dict | None) -> dict:
    out = {"events": [fact_text(h.fact) for h in new_facts], "surprises": list(outlook.surprises), "orders": [], "effect": []}
    old_orders = {o["id"]: o for o in before["orders"]} if before else {}
    if before:
        for row in rows:
            old = old_orders.get(row["id"])
            if old is None:
                out["orders"].append(f"new {'rush ' if row['rush'] else ''}order {row['id']}: {row['qty']} {row['product']} due day {row['due']}")
                continue
            if old["qty"] != row["qty"]:
                out["orders"].append(f"{row['id']} changed from {old['qty']} to {row['qty']} units")
            if old["due"] != row["due"]:
                out["orders"].append(f"{row['id']} is now due day {row['due']} instead of day {old['due']}")
            if old["late_days"] != row["late_days"]:
                out["effect"].append({"order": row["id"], "before": old["late_days"], "after": row["late_days"], "why": row["why"]})
        out["effect"].sort(key=lambda e: e["before"] - e["after"])
    return out


def build_view(outlook: Outlook, plan: Plan, needs: dict[str, MaterialNeed], new_facts: list[HeardFact], before: dict | None) -> dict:
    rows = order_rows(outlook, plan)
    f = plan.forecast
    factory = outlook.factory
    return {
        "day": outlook.today,
        "date": factory.date_of(outlook.today),
        "last_day": outlook.last_day,
        "days": day_list(outlook),
        "dates": [factory.date_of(d)[:10] for d in day_list(outlook)],
        "stations": station_rows(outlook, plan),
        "orders": rows,
        "materials": material_rows(outlook, plan, needs),
        "changes": changes(outlook, rows, plan, new_facts, before),
        "totals": {
            "late_orders": sum(r["risk"] == "late" for r in rows),
            "late_cost": round(f.late_penalty),
            "overtime_cost": round(f.overtime_cost),
            "expedite_cost": round(f.expedite_cost),
            "open_orders": len(rows),
            "buy_value": round(sum(factory.purchase_value(p.material, p.supplier, p.qty) for p in plan.purchases)),
            "buy_premium": round(sum(factory.expedite_premium(p.material, p.supplier, p.qty) for p in plan.purchases if p.expedite)),
            "stock_value": round(sum(q * factory.materials[m].unit_cost for m, q in outlook.stock.items())),
        },
    }


def buys_text(row: dict) -> str:
    return ", ".join(f"{b['qty']} from {b['supplier']}{' expedited' if b['expedite'] else ''}, day {b['arrival']}" for b in row["buys"]) or "nothing"


def compare(old: dict, new: dict) -> dict:
    labels = {
        "late_orders": "Orders that will be late",
        "late_cost": "Late penalties still to come (RM)",
        "overtime_cost": "Overtime (RM)",
        "expedite_cost": "Extra paid for fast delivery (RM)",
        "buy_value": "Material to buy today (RM)",
    }
    same_day = old["day"] == new["day"]
    out = {"same_day": same_day, "totals": [], "orders": [], "buys": [], "stations": []}
    for key, label in labels.items():
        if key != "buy_value" or same_day:
            out["totals"].append({"label": label, "before": old["totals"][key], "after": new["totals"][key]})
    before = {o["id"]: o for o in old["orders"]}
    for o in new["orders"]:
        was = before.get(o["id"])
        if was is None or (was["done_day"], was["late_days"], was["qty"], was["due"]) != (o["done_day"], o["late_days"], o["qty"], o["due"]):
            out["orders"].append({"before": was, "after": o})
    out["orders"].sort(key=lambda r: (r["before"]["late_days"] if r["before"] else 0) - r["after"]["late_days"])
    still_open = {o["id"] for o in new["orders"]}
    out["gone"] = [o for o in old["orders"] if o["id"] not in still_open]
    if same_day:
        old_materials = {m["id"]: m for m in old["materials"]}
        for m in new["materials"]:
            was, now = buys_text(old_materials[m["id"]]), buys_text(m)
            if was != now:
                out["buys"].append({"material": m["id"], "before": was, "after": now})
        old_stations = {s["id"]: s for s in old["stations"]}
        for s in new["stations"]:
            was = old_stations[s["id"]]
            if was["runs"] != s["runs"] or was["overtime"] != s["overtime"]:
                out["stations"].append({"station": s, "before": was, "after": s})
    return out
