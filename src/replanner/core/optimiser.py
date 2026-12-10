import math
import random
import time
from dataclasses import dataclass, field, replace

from replanner.core.buying import Purchase
from replanner.core.outlook import Outlook
from replanner.core.twin import Choice, Forecast, Twin


@dataclass
class SearchRules:
    evaluations: int = 1500
    seconds: float = 4.0
    seed: int = 1
    early_weight: float = 0.05
    overtime_days: int = 4
    overtime_steps: tuple[int, ...] = (0, 30, 60, 90, 120)
    expedite_days: int = 6
    start_heat: float = 0.02
    slip: dict[str, int] = field(default_factory=dict)


@dataclass
class Plan:
    day: int
    runs: list[dict]
    overtime: dict[str, int]
    purchases: list[Purchase]
    choice: Choice
    forecast: Forecast
    evaluations: int = 0
    seconds: float = 0.0
    first_score: float = 0.0
    notes: list[str] = field(default_factory=list)

    def payload(self) -> dict:
        return {
            "day": self.day,
            "runs": self.runs,
            "overtime": self.overtime,
            "purchases": [
                {"material": p.material, "supplier": p.supplier, "qty": p.qty, "expedite": p.expedite} for p in self.purchases
            ],
        }


def starting_sequences(outlook: Outlook) -> list[list[int]]:
    orders = outlook.orders
    minutes = []
    for o in orders:
        product = outlook.factory.products[o.product]
        minutes.append(sum(product.minutes[s] * max(0, o.qty - o.done[s]) for s in product.route))
    everyone = range(len(orders))
    by_due = sorted(everyone, key=lambda i: (orders[i].due, -orders[i].penalty))
    by_value = sorted(everyone, key=lambda i: minutes[i] / orders[i].penalty)
    by_slack = sorted(everyone, key=lambda i: orders[i].due - outlook.today - minutes[i] / 480)

    def urgency(i):
        slack = max(0.0, orders[i].due - outlook.today - minutes[i] / 600)
        return orders[i].penalty / max(1.0, minutes[i]) * math.exp(-slack / 3)

    by_urgency = sorted(everyone, key=urgency, reverse=True)
    by_product = sorted(everyone, key=lambda i: (orders[i].due // 3, orders[i].product, orders[i].due))
    return [by_due, by_value, by_slack, by_urgency, by_product]


def late_and_waiting(forecast: Forecast, outlook: Outlook) -> list[int]:
    late = []
    for i, waits in forecast.waits.items():
        order = outlook.orders[i]
        done = forecast.done_day.get(i, outlook.last_day + 1)
        if done > order.due and order.due <= outlook.last_day and any(w in outlook.factory.materials for w in waits):
            late.append(i)
    return sorted(late, key=lambda i: -outlook.orders[i].penalty)


def missing_parts(twin: Twin, outlook: Outlook, order: int, start_day: int) -> dict[str, int]:
    o = outlook.orders[order]
    at = min(start_day, outlook.last_day) - outlook.today
    bundle = {}
    for line in outlook.bom(o.product, min(start_day, outlook.last_day)):
        need = line.qty * max(0, twin.need_good[order][outlook.factory.products[o.product].route.index(line.station)] - o.done[line.station]) * 1.02
        index = twin.material_index[line.material]
        have = twin.stock[index] + sum(qty for day in twin.arrivals[: at + 1] for m, qty in day if m == index)
        if need > have:
            bundle[line.material] = math.ceil((need - have) / twin.lot_size(line.material))
    return bundle


def with_bundle(choice: Choice, bundle: dict[str, int], day: int, first: int | None = None) -> Choice:
    new = choice.copy()
    for material, lots in bundle.items():
        new.expedite[material, day] = new.expedite.get((material, day), 0) + lots
    if first is not None:
        new.sequence.remove(first)
        new.sequence.insert(0, first)
    return new


class Budget:
    def __init__(self, rules: SearchRules):
        self.limit, self.seconds = rules.evaluations, rules.seconds
        self.started, self.used = time.perf_counter(), 0

    @property
    def elapsed(self) -> float:
        return time.perf_counter() - self.started

    @property
    def spent(self) -> float:
        return max(self.used / self.limit, self.elapsed / self.seconds)

    def score(self, twin: Twin, choice: Choice) -> float:
        self.used += 1
        return twin.run(choice).score


def buy_rescues(twin: Twin, outlook: Outlook, best: Choice, best_score: float, rules: SearchRules, budget: Budget, stop_at: float, blocked: set[str]) -> tuple[Choice, float]:
    improved = True
    while improved and budget.spent < stop_at:
        improved = False
        base = best
        forecast = twin.run(base, detail=True)
        waiting = late_and_waiting(forecast, outlook)
        for day in range(outlook.today, min(outlook.last_day, outlook.today + rules.expedite_days) + 1):
            for i in waiting:
                bundle = missing_parts(twin, outlook, i, day + outlook.factory.expedite_lead)
                if not bundle or (day == outlook.today and blocked.intersection(bundle)):
                    continue
                for first in (i, None):
                    if budget.spent > stop_at:
                        return best, best_score
                    candidate = with_bundle(base, bundle, day, first)
                    score = budget.score(twin, candidate)
                    if score < best_score - 1e-6:
                        best, best_score, improved = candidate, score, True
    return best, best_score


def neighbour(choice: Choice, rng: random.Random, outlook: Outlook, rules: SearchRules, stations: int, blocked: set[str]) -> Choice:
    new = choice.copy()
    kind = rng.random()
    n = len(new.sequence)
    if kind < 0.7 and n > 1:
        a = rng.randrange(n)
        item = new.sequence.pop(a)
        reach = max(2, n // 3)
        b = min(n - 1, max(0, a + rng.randint(-reach, reach)))
        new.sequence.insert(b, item)
    elif kind < 0.88 or not new.expedite:
        day = min(outlook.last_day, outlook.today + rng.randrange(rules.overtime_days))
        key = (day, rng.randrange(stations))
        new.overtime[key] = min(rng.choice(rules.overtime_steps), outlook.factory.overtime_max)
    else:
        material, day = key = rng.choice(list(new.expedite))
        lots = new.expedite.pop(key)
        action = rng.random()
        if action < 0.35 and lots > 1:
            new.expedite[key] = lots - 1
        elif action < 0.7:
            earliest = outlook.today + (material in blocked)
            later = min(outlook.last_day, max(earliest, day + rng.choice((-2, -1, 1, 2))))
            new.expedite[material, later] = new.expedite.get((material, later), 0) + lots
    return new


def search(outlook: Outlook, purchases: list[Purchase], rules: SearchRules, previous: Choice | None = None, blocked: set[str] | None = None) -> Plan:
    blocked = blocked or set()
    if "overtime" in blocked:
        rules = replace(rules, overtime_steps=(0,))
    rng = random.Random(rules.seed * 1000 + outlook.today)
    budget = Budget(rules)
    arrivals: dict[tuple[str, int], float] = {}
    for p in purchases:
        day = p.arrival + rules.slip.get(p.supplier, 0)
        arrivals[p.material, day] = arrivals.get((p.material, day), 0) + p.qty
    twin = Twin(outlook, arrivals, early_weight=rules.early_weight, slip=rules.slip)
    starts = [Choice(s) for s in starting_sequences(outlook)]
    if previous is not None:
        starts.append(previous)
    scored = sorted(((budget.score(twin, c), n, c) for n, c in enumerate(starts)), key=lambda x: (x[0], x[1]))
    first_score, _, best = scored[0]
    best_score, current, current_score = first_score, best, first_score
    rescue_times = [0.2, 0.6]
    while outlook.orders and budget.spent < 1:
        if rescue_times and budget.spent >= rescue_times[0]:
            stop_at = rescue_times.pop(0) + 0.25
            best, best_score = buy_rescues(twin, outlook, best, best_score, rules, budget, stop_at, blocked)
            current, current_score = best, best_score
            continue
        heat = max(1.0, rules.start_heat * first_score) * (1 - budget.spent) ** 2 + 0.5
        candidate = neighbour(current, rng, outlook, rules, len(twin.station_ids), blocked)
        score = budget.score(twin, candidate)
        if score <= current_score or rng.random() < math.exp((current_score - score) / heat):
            current, current_score = candidate, score
            if score < best_score - 1e-9:
                best, best_score = candidate, score
        if budget.used % 400 == 0:
            current, current_score = best, best_score
    return make_plan(twin, outlook, best, purchases, budget.used, budget.elapsed, first_score)


def less_rushed(outlook: Outlook, purchase: Purchase, rushed: list[Purchase]) -> Purchase | None:
    already = sum(r.qty for r in rushed if r.material == purchase.material)
    if not already:
        return purchase
    left = purchase.qty - already
    if left <= 0:
        return None
    option = outlook.factory.materials[purchase.material].option(purchase.supplier)
    return replace(purchase, qty=option.round_up(left))


def make_plan(twin: Twin, outlook: Outlook, choice: Choice, purchases: list[Purchase], evaluations: int = 1, seconds: float = 0.0, first_score: float = 0.0) -> Plan:
    forecast = twin.run(choice, detail=True)
    runs = [
        {"order": outlook.orders[i].id, "station": sid, "qty": qty}
        for day, sid, i, qty in forecast.runs
        if day == outlook.today
    ]
    overtime = {sid: minutes for (day, sid), minutes in forecast.overtime_used.items() if day == outlook.today}
    rushed = []
    for (material, day), lots in sorted(choice.expedite.items()):
        if day == outlook.today and lots:
            option = twin.expedite_option(material)
            qty = twin.lot_size(material) * lots
            rushed.append(Purchase(material, option.supplier, qty, True, "expedite", day + outlook.factory.expedite_lead))
    bought = rushed + [p for p in (less_rushed(outlook, p, rushed) for p in purchases) if p]
    return Plan(outlook.today, runs, overtime, bought, choice, forecast, evaluations, seconds, first_score)
