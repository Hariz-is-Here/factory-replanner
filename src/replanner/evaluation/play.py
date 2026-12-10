import time
from dataclasses import dataclass, field
from pathlib import Path

from replanner.ai.flow import Tools, build_flow, run_flow
from replanner.ai.model import Model
from replanner.ai.reader import Message
from replanner.core.buying import BuyingRules
from replanner.core.decisions import ApprovalLimits, blocked_by
from replanner.core.demand import DemandHistory, usual_slip
from replanner.core.factory import Factory
from replanner.core.optimiser import SearchRules
from replanner.core.outlook import read_probe
from replanner.evaluation.simulator import LocalSimulator, simulator_dir, true_facts


@dataclass
class Played:
    report: dict
    replan_seconds: list[float] = field(default_factory=list)
    fallbacks: int = 0
    cut_runs: int = 0
    buy_value: float = 0.0
    days: list[dict] = field(default_factory=list)


def to_messages(briefing: dict) -> list[Message]:
    return [Message(m["id"], m["day"], m["from_"], m["channel"], m["text"]) for m in briefing["inbox"]]


def play(scenario: dict | Path, model: Model | None = None, perfect_reading: bool = False, ignore_messages: bool = False, approve: bool = True, search: SearchRules | None = None, buying: BuyingRules | None = None, keep_days: bool = False) -> Played:
    simulator = LocalSimulator(scenario)
    factory = Factory.from_master(simulator.master())
    history_dir = simulator_dir() / "history"
    history = DemandHistory.read(history_dir / "orders_history.csv")
    rules = search or SearchRules(evaluations=1500, seconds=60)
    rules.slip = usual_slip(history_dir / "supplier_history.csv")
    tools = Tools(factory, history, lambda p: simulator.submit(p, True), model=model, search=rules, buying=buying or BuyingRules(), limits=ApprovalLimits(), quick_first=model is None)
    flow = build_flow(tools)
    played = Played({})
    known, before = [], None
    while True:
        briefing = simulator.briefing()
        if briefing["finished"]:
            break
        if perfect_reading:
            known = true_facts(simulator.scenario, briefing["day"])
        started = time.perf_counter()
        state = {
            "briefing": briefing,
            "probe": read_probe(simulator.submit({}, True)),
            "messages": [] if perfect_reading or ignore_messages else to_messages(briefing),
            "known": known,
            "before": before,
        }
        result = run_flow(flow, state)
        if not approve and result["decisions"]:
            blocked = blocked_by(result["decisions"])
            result = run_flow(flow, {**state, "blocked": blocked})
        played.replan_seconds.append(time.perf_counter() - started)
        played.fallbacks += result["fallback"]
        if not perfect_reading:
            known = [*known, *(f.heard for c in result["checked"] for f in c.facts)]
        before = result["view"]
        outcome = simulator.submit(result["plan"].payload())
        played.cut_runs += sum(1 for r in outcome["runs"] if r["limited_by"])
        played.buy_value += before["totals"]["buy_value"]
        if keep_days:
            played.days.append({"view": before, "explanation": result["explanation"], "decisions": result["decisions"], "checked": result["checked"], "notes": result.get("notes", []), "timings": result["timings"]})
    played.report = simulator.report()
    return played
