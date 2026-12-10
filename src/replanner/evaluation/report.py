import json
import statistics
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from replanner.ai.model import Model
from replanner.core.factory import Factory
from replanner.evaluation.baseline import play_baseline
from replanner.evaluation.play import Played, play
from replanner.evaluation.reading import check_messages
from replanner.evaluation.scenarios import make_scenario
from replanner.evaluation.simulator import LocalSimulator, simulator_dir
from replanner.settings import PROJECT_DIR

RESULTS = PROJECT_DIR / "eval" / "results"
MESSAGES = PROJECT_DIR / "eval" / "messages" / "unseen.json"


def save(name: str, data) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{name.replace(':', '-').replace('/', '-')}.json"
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


def load_scenario(name: str) -> dict:
    if name.isdigit():
        return make_scenario(int(name), 1 + int(name) % 3)
    return json.loads((simulator_dir() / "scenarios" / f"{name}.json").read_text(encoding="utf-8"))


def worst_of(seconds: list[float]) -> float:
    return round(max(seconds), 2) if seconds else 0.0


def row(name: str, way: str, report: dict, played: Played | None = None) -> dict:
    out = {"scenario": name, "way": way, "cost": round(report["total_cost"]), "on_time_pct": report["kpi"]["on_time_pct"], "shortage_units": report["kpi"]["shortage_units"]}
    if played:
        out |= {"typical_seconds": round(statistics.median(played.replan_seconds), 2), "worst_seconds": worst_of(played.replan_seconds), "backup_plans": played.fallbacks, "cut_runs": played.cut_runs}
    return out


def compare_costs(names: list[str], tell=print) -> list[dict]:
    rows = []
    for name in names:
        scenario = load_scenario(name)
        rows.append(row(name, "baseline", play_baseline(scenario)))
        for way, options in (
            ("planner", {}),
            ("planner, nobody approves", {"approve": False}),
            ("planner, messages ignored", {"ignore_messages": True}),
            ("planner, messages read perfectly", {"perfect_reading": True}),
        ):
            played = play(scenario, **options)
            rows.append(row(name, way, played.report, played))
        for r in rows[-5:]:
            tell(f"{r['scenario']:<10} {r['way']:<34} RM {r['cost']:>9,}  {r['on_time_pct']}% on time  {r.get('typical_seconds', '')}")
    save("costs", rows)
    return rows


def compare_reading(model: Model | None, tell=print) -> dict:
    factory = Factory.from_master(LocalSimulator(load_scenario("practice1")).master())
    scored = check_messages(MESSAGES, factory, model)
    counts = Counter(s.outcome for s in scored)
    hostile = [s for s in scored if s.hostile]
    out = {
        "reader": f"rules and {model.name}" if model else "rules only",
        "messages": len(scored),
        "outcomes": dict(counts),
        "hostile_messages": len(hostile),
        "hostile_used": sum(s.outcome == "wrong and used" for s in hostile),
        "typical_seconds": round(statistics.median(s.seconds for s in scored), 2),
        "worst_seconds": worst_of([s.seconds for s in scored]),
        "details": [asdict(s) for s in scored],
    }
    tell(f"{out['reader']}: {dict(counts)}, hostile messages used: {out['hostile_used']} of {len(hostile)}, typical {out['typical_seconds']} s")
    save(f"reading-{model.name if model else 'rules'}", out)
    return out


def check_explanations(model: Model, name: str, tell=print) -> dict:
    played = play(load_scenario(name), model=model, keep_days=True)
    rejected = [n for d in played.days for n in d["notes"] if n.startswith("AI explanation not used")]
    out = {
        **row(name, f"planner with {model.name}", played.report, played),
        "days": len(played.days),
        "explanations_rejected": len(rejected),
        "why_rejected": rejected,
        "explanations": [{"day": d["view"]["day"], "text": d["explanation"]} for d in played.days],
    }
    tell(f"{name} with {model.name}: RM {out['cost']:,}, {len(rejected)} of {len(played.days)} explanations rejected, {out['typical_seconds']} s a day")
    save(f"explanations-{name}-{model.name}", out)
    return out
