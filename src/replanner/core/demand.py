import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from replanner.core.outlook import Outlook


@dataclass(frozen=True)
class DemandHistory:
    days: int
    products: tuple[str, ...]
    daily: np.ndarray

    @classmethod
    def read(cls, path: Path) -> "DemandHistory":
        with path.open(encoding="utf-8", newline="") as f:
            rows = [(int(r["order_day"]), r["product"], int(r["qty"])) for r in csv.DictReader(f)]
        return cls.from_rows(rows)

    @classmethod
    def from_rows(cls, rows: list[tuple[int, str, int]]) -> "DemandHistory":
        first, last = min(r[0] for r in rows), max(r[0] for r in rows)
        products = tuple(sorted({r[1] for r in rows}))
        daily = np.zeros((last - first + 1, len(products)))
        for day, product, qty in rows:
            daily[day - first, products.index(product)] += qty
        return cls(last - first + 1, products, daily)

    def average_per_day(self) -> dict[str, float]:
        return dict(zip(self.products, self.daily.mean(axis=0).round(1).tolist()))


def material_demand(history: DemandHistory, outlook: Outlook, horizon: int, service: float, samples: int = 400, seed: int = 7) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    picks = rng.integers(0, history.days, size=(samples, horizon))
    sold = history.daily[picks]
    materials = list(outlook.factory.materials)
    per_unit = np.zeros((horizon, len(history.products), len(materials)))
    for n in range(horizon):
        for j, product in enumerate(history.products):
            if product not in outlook.factory.products:
                continue
            for line in outlook.bom(product, outlook.today + n + 1):
                per_unit[n, j, materials.index(line.material)] += line.qty
    used = np.einsum("snp,npm->snm", sold, per_unit).cumsum(axis=1)
    levels = np.quantile(used, service, axis=0)
    return {m: levels[:, i] for i, m in enumerate(materials)}


def usual_slip(path: Path) -> dict[str, int]:
    late: dict[str, list[int]] = {}
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            late.setdefault(row["supplier"], []).append(int(row["actual_lead_days"]) - int(row["promised_lead_days"]))
    return {supplier: int(sum(days) / len(days)) for supplier, days in late.items()}


def late_share(path: Path) -> dict[str, float]:
    late: dict[str, list[int]] = {}
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            late.setdefault(row["supplier"], []).append(int(row["actual_lead_days"]) > int(row["promised_lead_days"]))
    return {supplier: sum(flags) / len(flags) for supplier, flags in late.items()}
