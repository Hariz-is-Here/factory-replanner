import math
from dataclasses import dataclass, field

from replanner.core.outlook import Outlook

UNLIMITED = 10**9


@dataclass
class Choice:
    sequence: list[int]
    overtime: dict[tuple[int, int], int] = field(default_factory=dict)
    expedite: dict[tuple[str, int], int] = field(default_factory=dict)

    def copy(self) -> "Choice":
        return Choice(list(self.sequence), dict(self.overtime), dict(self.expedite))


@dataclass
class Forecast:
    cost: float = 0.0
    score: float = 0.0
    late_penalty: float = 0.0
    overtime_cost: float = 0.0
    expedite_cost: float = 0.0
    done_day: dict[int, int] = field(default_factory=dict)
    runs: list[tuple[int, str, int, int]] = field(default_factory=list)
    overtime_used: dict[tuple[int, str], int] = field(default_factory=dict)
    load: dict[tuple[int, str], float] = field(default_factory=dict)
    material_use: dict[tuple[str, int], float] = field(default_factory=dict)
    waits: dict[int, dict[str, int]] = field(default_factory=dict)


class Twin:
    def __init__(self, outlook: Outlook, arrivals: dict[tuple[str, int], float] | None = None, early_weight: float = 0.05, slip: dict[str, int] | None = None, unlimited: bool = False):
        self.outlook = outlook
        self.factory = factory = outlook.factory
        self.early_weight = early_weight
        self.unlimited = unlimited
        self.station_ids = list(factory.stations)
        self.material_ids = list(factory.materials)
        self.material_index = {m: i for i, m in enumerate(self.material_ids)}
        self.setup = [s.setup for s in factory.stations.values()]
        self.days = list(outlook.days())
        self.capacity = [[outlook.capacity[s, d] for s in self.station_ids] for d in self.days]
        self.stock = [outlook.stock.get(m, 0.0) for m in self.material_ids]
        self.arrivals: list[list[tuple[int, float]]] = [[] for _ in self.days]
        for p in outlook.purchases:
            self._arrive(p.material, p.expected + (slip or {}).get(p.supplier, 0), p.qty)
        for (material, day), qty in (arrivals or {}).items():
            self._arrive(material, day, qty)
        self._load_products()
        self._load_orders()

    def _arrive(self, material: str, day: int, qty: float) -> None:
        at = max(day, self.days[0] + 1) - self.days[0]
        if at < len(self.days):
            self.arrivals[at].append((self.material_index[material], qty))

    def _load_products(self) -> None:
        self.product_ids = sorted({o.product for o in self.outlook.orders})
        self.product_index = {p: i for i, p in enumerate(self.product_ids)}
        self.route = [[self.station_ids.index(s) for s in self.factory.products[p].route] for p in self.product_ids]
        self.minutes = [[self.factory.products[p].minutes[s] for s in self.factory.products[p].route] for p in self.product_ids]
        self.scrap, self.bom = [], []
        for day in self.days:
            scrap_row, bom_row = [], []
            for p in self.product_ids:
                route = self.factory.products[p].route
                lines = self.outlook.bom(p, day)
                scrap_row.append([self.outlook.scrap(s, p, day) for s in route])
                bom_row.append([[(self.material_index[l.material], l.qty) for l in lines if l.station == s] for s in route])
            self.scrap.append(scrap_row)
            self.bom.append(bom_row)
        self.last_product = [self.product_index.get(self.outlook.last_product.get(s), -1) for s in self.station_ids]

    def _load_orders(self) -> None:
        self.orders = self.outlook.orders
        self.order_product = [self.product_index[o.product] for o in self.orders]
        self.stage_at = []
        self.visits = [[] for _ in self.station_ids]
        self.start_good, self.need_good, self.start_cap = [], [], []
        for i, o in enumerate(self.orders):
            p = self.order_product[i]
            route = self.route[p]
            stage = {s: k for k, s in enumerate(route)}
            self.stage_at.append(stage)
            good = [o.done[s] for s in self.factory.products[o.product].route]
            need = [0] * len(route)
            need[-1] = o.qty
            for k in range(len(route) - 1, 0, -1):
                still = max(0, need[k] - good[k])
                need[k - 1] = good[k] + math.ceil(still / (1 - self.scrap[0][p][k]) - 1e-9)
            self.start_good.append(good)
            self.need_good.append(need)
            self.start_cap.append(math.ceil(o.qty * 1.15))

    def run(self, choice: Choice, detail: bool = False) -> Forecast:
        result = Forecast()
        stock = list(self.stock)
        good = [list(g) for g in self.start_good]
        last_product = list(self.last_product)
        arrivals = [list(a) for a in self.arrivals]
        for (material, order_day), lots in choice.expedite.items():
            if lots:
                self._expedite(result, arrivals, material, order_day, lots)
        is_open = [True] * len(self.orders)
        by_station = [[i for i in choice.sequence if s in self.stage_at[i]] for s in range(len(self.station_ids))]
        remaining = len(self.orders)
        for at, day in enumerate(self.days):
            for m, qty in arrivals[at]:
                stock[m] += qty
            if remaining:
                for s in range(len(self.station_ids)):
                    self._run_station(result, choice, s, at, day, by_station[s], is_open, good, stock, last_product, detail)
            for i, o in enumerate(self.orders):
                if not is_open[i]:
                    continue
                if good[i][-1] >= o.qty:
                    is_open[i] = False
                    remaining -= 1
                    result.done_day[i] = day
                    result.score += self.early_weight * o.penalty * (day - self.days[0])
                elif day >= o.due:
                    result.late_penalty += o.penalty
        for i, o in enumerate(self.orders):
            if is_open[i]:
                result.score += self.early_weight * o.penalty * (len(self.days) + 1)
        result.cost = result.late_penalty + result.overtime_cost + result.expedite_cost
        result.score += result.cost
        return result

    def _expedite(self, result, arrivals, material, order_day, lots) -> None:
        option = self.expedite_option(material)
        qty = self.lot_size(material) * lots
        result.expedite_cost += self.factory.expedite_premium(material, option.supplier, qty)
        result.score -= 0.1 * (order_day - self.days[0])
        at = order_day + self.factory.expedite_lead - self.days[0]
        if at < len(arrivals):
            arrivals[at].append((self.material_index[material], qty))

    def expedite_option(self, material: str):
        return self.factory.materials[material].fastest

    def lot_size(self, material: str) -> int:
        return self.expedite_option(material).moq

    def _run_station(self, result, choice, s, at, day, visitors, is_open, good, stock, last_product, detail) -> None:
        regular = self.capacity[at][s]
        limit = regular + choice.overtime.get((day, s), 0)
        if limit <= 0:
            return
        used = 0.0
        setup = self.setup[s]
        before = last_product[s]
        groups: dict[int, list[tuple[int, int]]] = {}
        for i in visitors:
            if not is_open[i]:
                continue
            k = self.stage_at[i][s]
            p = self.order_product[i]
            mine = good[i]
            minutes = self.minutes[p][k]
            scrap = self.scrap[at][p][k]
            while True:
                need = self.need_good[i][k] - mine[k]
                waiting = (self.start_cap[i] if k == 0 else mine[k - 1]) - mine[k]
                if need <= 0 or waiting <= 0:
                    break
                want = math.ceil(need / (1 - scrap) - 1e-9)
                if want > waiting:
                    want = waiting
                extra = 0 if p in groups or p == before else setup
                room = int((limit - used - extra) / minutes + 1e-6)
                qty = want if want < room else room
                short = None
                if not self.unlimited:
                    for m, per_unit in self.bom[at][p][k]:
                        can = int(stock[m] / per_unit + 1e-9)
                        if can < qty:
                            qty, short = can, m
                if qty < want and detail:
                    reason = self.material_ids[short] if short is not None else self.station_ids[s]
                    waits = result.waits.setdefault(i, {})
                    waits[reason] = waits.get(reason, 0) + 1
                if qty <= 0:
                    break
                used += extra + qty * minutes
                for m, per_unit in self.bom[at][p][k]:
                    stock[m] -= per_unit * qty
                    if detail:
                        key = (self.material_ids[m], day)
                        result.material_use[key] = result.material_use.get(key, 0) + per_unit * qty
                mine[k] += round(qty * (1 - scrap))
                groups.setdefault(p, []).append((i, qty))
                if qty < want:
                    break
        if not groups:
            return
        if before in groups and len(groups) > 1:
            groups = {before: groups.pop(before), **groups}
        last_product[s] = next(reversed(groups))
        if used > regular:
            result.overtime_cost += math.ceil(used - regular) * self.factory.overtime_cost
        if detail:
            sid = self.station_ids[s]
            result.load[day, sid] = used
            if used > regular:
                result.overtime_used[day, sid] = math.ceil(used - regular)
            for members in groups.values():
                result.runs.extend((day, sid, i, qty) for i, qty in members)
