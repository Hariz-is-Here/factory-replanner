import importlib
import json
import os
import sys
from pathlib import Path

from replanner.core.facts import BomChange, Breakdown, HeardFact, QualityHold, SupplierDelay, YieldDrop

PROJECT_DIR = Path(__file__).resolve().parents[3]


def simulator_dir() -> Path:
    return Path(os.environ.get("SIM_DIR") or PROJECT_DIR.parent / "factory-sim")


def load_engine():
    sys.dont_write_bytecode = True
    app = str(simulator_dir() / "app")
    if app not in sys.path:
        sys.path.insert(0, app)
    return importlib.import_module("sim"), importlib.import_module("master")


class LocalSimulator:
    def __init__(self, scenario: dict | Path):
        self.engine, self.master_data = load_engine()
        if isinstance(scenario, Path):
            scenario = json.loads(scenario.read_text(encoding="utf-8"))
        self.scenario = scenario
        self.sim = self.engine.Sim(json.loads(json.dumps(scenario)))

    def master(self) -> dict:
        m = self.master_data
        return {
            "stations": {k: {"name": v[0], "capacity_min_per_day": v[1], "setup_min": v[2]} for k, v in m.STATIONS.items()},
            "overtime": {"max_min_per_station_per_day": m.OT_MAX_MIN, "cost_per_min": m.OT_COST_PER_MIN},
            "products": {
                k: {"name": v[0], "routing_min_per_unit": v[1], "bom": [{"material": a, "qty": q, "station": s} for a, q, s in v[2]]}
                for k, v in m.PRODUCTS.items()
            },
            "materials": {
                k: {
                    "name": v[0],
                    "unit_cost": v[1],
                    "supplier_options": [
                        {"supplier": o[0], "lead_days": o[1], "moq": o[2], "order_multiple": o[3], "price_factor": o[4]} for o in v[2]
                    ],
                }
                for k, v in m.MATERIALS.items()
            },
            "suppliers": m.SUPPLIERS,
            "expedite": {"lead_days": m.EXPEDITE_LEAD, "price_factor": m.EXPEDITE_PREMIUM},
            "costs": {"holding_rate_per_day": m.HOLD_RATE},
            "calendar": self.sim.sc.get("calendar", {}),
        }

    def briefing(self) -> dict:
        return self.sim.briefing()

    def submit(self, plan: dict, dry_run: bool = False) -> dict:
        return self.sim.submit(plan, dry_run)

    def report(self) -> dict:
        return self.sim.report()


def true_fact(event: dict):
    kind = event["type"]
    if kind == "breakdown":
        first = min(int(d) for d in event["loss"])
        capacity = {"S3": 720, "S5": 720, "S6": 720}.get(event["station"], 480)
        share = min(1.0, max(event["loss"].values()) / capacity)
        return Breakdown(station=event["station"], from_day=first, days=event.get("est_days", len(event["loss"])), loss_share=share, firm=True)
    if kind == "bom_change":
        return BomChange(
            product=event["product"],
            remove_material=event["remove"]["material"],
            add_material=event["add"]["material"],
            qty_per_unit=event["add"]["qty"],
            effective_day=event["effective_day"],
        )
    if kind == "supplier_delay":
        return SupplierDelay(supplier=event["supplier"], arrival_from=event["arr_from"], arrival_to=event["arr_to"], delay_days=event["delay_days"])
    if kind == "quality_hold":
        return QualityHold(material=event["material"], qty=event["qty"], day=event["day"])
    if kind == "yield_drop":
        return YieldDrop(station=event["station"], product=event.get("product"), scrap=event["scrap"], from_day=min(event["days"]), to_day=max(event["days"]))
    return None


def true_facts(scenario: dict, day: int) -> list[HeardFact]:
    out = []
    for e in scenario["events"]:
        if e["announce_day"] <= day:
            fact = true_fact(e)
            if fact is not None:
                out.append(HeardFact(fact=fact, heard_day=e["announce_day"], message_id=e["id"]))
    return out
