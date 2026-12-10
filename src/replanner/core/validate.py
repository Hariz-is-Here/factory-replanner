import math

from replanner.core.factory import Factory

MAX_PURCHASE_VALUE = 1_500_000


def check_plan(payload: dict, briefing: dict, factory: Factory) -> list[str]:
    problems = []
    if payload.get("day") != briefing["day"]:
        problems.append(f"the plan is for day {payload.get('day')} but today is day {briefing['day']}")
    orders = {o["id"]: o for o in briefing["orders"]}
    started: dict[str, int] = {}
    for run in payload.get("runs", []):
        order, station, qty = orders.get(run.get("order")), run.get("station"), run.get("qty")
        if order is None:
            problems.append(f"run for unknown or closed order {run.get('order')}")
            continue
        route = factory.products[order["product"]].route
        if station not in route:
            problems.append(f"{order['id']} does not use {station}")
            continue
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            problems.append(f"{order['id']} at {station} has a wrong quantity ({qty})")
            continue
        if station == route[0]:
            started[order["id"]] = started.get(order["id"], 0) + qty
    for oid, qty in started.items():
        order = orders[oid]
        first = factory.products[order["product"]].route[0]
        if qty + order["wip"][first] > math.ceil(order["qty"] * 1.15) + 1:
            problems.append(f"{oid} would start more than 115% of its quantity")
    for station, minutes in payload.get("overtime", {}).items():
        if station not in factory.stations or not isinstance(minutes, int) or not 0 <= minutes <= factory.overtime_max:
            problems.append(f"overtime {minutes} at {station} is not allowed")
    value = 0.0
    for buy in payload.get("purchases", []):
        material = factory.materials.get(buy.get("material"))
        option = material.option(buy.get("supplier")) if material else None
        qty = buy.get("qty")
        if option is None:
            problems.append(f"{buy.get('supplier')} does not sell {buy.get('material')}")
        elif not isinstance(qty, int) or qty < option.moq or qty % option.multiple:
            problems.append(f"{qty} {material.id} does not match the order size of {option.supplier}")
        else:
            value += factory.purchase_value(material.id, option.supplier, qty)
    if value > MAX_PURCHASE_VALUE:
        problems.append(f"purchases of RM {value:,.0f} are above the limit of RM {MAX_PURCHASE_VALUE:,.0f} a day")
    return problems


def check_dry_run(result: dict) -> list[str]:
    if result.get("error"):
        return [f"the factory refused the plan: {result['error']}"]
    problems = [str(w) for w in result.get("warnings", [])]
    for run in result.get("runs", []):
        missing = run["requested"] - run["done"] - run.get("scrapped", 0)
        if run["limited_by"] == "invalid":
            problems.append(f"run of {run['order']} at {run['station']} is not valid")
        elif missing > max(5, 0.05 * run["requested"]):
            problems.append(f"run of {run['order']} at {run['station']} is cut by {missing} ({run['limited_by']})")
    return problems
