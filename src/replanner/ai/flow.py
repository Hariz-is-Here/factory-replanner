import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass, field, replace
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from replanner.ai import tracing
from replanner.ai.checks import CheckedMessage, decide
from replanner.ai.explain import explain_with_model, template_text
from replanner.ai.model import Model
from replanner.ai.reader import Message, read_with_model
from replanner.ai.rules import read_with_rules
from replanner.core.buying import BuyingRules, due_order, plan_purchases
from replanner.core.decisions import ApprovalLimits, plan_decisions
from replanner.core.demand import DemandHistory
from replanner.core.facts import HeardFact
from replanner.core.factory import Factory
from replanner.core.optimiser import Plan, SearchRules, make_plan, search
from replanner.core.outlook import Outlook, Probe, build
from replanner.core.twin import Choice, Twin
from replanner.core.validate import check_dry_run, check_plan
from replanner.core.view import build_view


@dataclass
class Tools:
    factory: Factory
    history: DemandHistory
    dry_run: Callable[[dict], dict]
    model: Model | None = None
    buying: BuyingRules = field(default_factory=BuyingRules)
    search: SearchRules = field(default_factory=SearchRules)
    limits: ApprovalLimits = field(default_factory=ApprovalLimits)
    publish: Callable[[dict], None] | None = None
    something_newer: Callable[[], bool] | None = None
    quick_first: bool = True


class PlanState(TypedDict, total=False):
    briefing: dict
    probe: Probe
    messages: list[Message]
    known: list[HeardFact]
    blocked: set[str]
    before: dict | None
    checked: list[CheckedMessage]
    ai_read: bool
    facts_changed: bool
    outlook: Outlook
    needs: dict
    purchases: list
    plan: Plan
    problems: list[str]
    fallback: bool
    view: dict
    decisions: list[dict]
    explanation: str
    explained_by: str
    notes: list[str]
    timings: dict[str, float]
    overtaken: bool


class Overtaken(Exception):
    pass


def unless_overtaken(work: Callable, something_newer: Callable[[], bool] | None):
    if something_newer is None:
        return work()
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(copy_context().run, work)
        while not wait([future], timeout=0.5).done:
            if something_newer():
                raise Overtaken
        return future.result()
    finally:
        pool.shutdown(wait=False)


def heard_now(state: PlanState) -> list[HeardFact]:
    new = [f.heard for c in state.get("checked", []) for f in c.facts]
    return [*state.get("known", []), *new]


def timed(state: PlanState, name: str, started: float) -> dict[str, float]:
    timings = dict(state.get("timings", {}))
    timings[name] = round(timings.get(name, 0) + time.perf_counter() - started, 3)
    return timings


def simple_plan(outlook: Outlook, purchases: list) -> Plan:
    arrivals: dict[tuple[str, int], float] = {}
    for p in purchases:
        arrivals[p.material, p.arrival] = arrivals.get((p.material, p.arrival), 0) + p.qty
    return make_plan(Twin(outlook, arrivals), outlook, Choice(due_order(outlook)), purchases)


def build_flow(tools: Tools):
    factory = tools.factory

    def read_quickly(state: PlanState) -> dict:
        started = time.perf_counter()
        checked = [decide(m, factory, read_with_rules(m, factory)) for m in state.get("messages", [])]
        return {"checked": checked, "ai_read": False, "facts_changed": False, "timings": timed(state, "quick_read", started)}

    def read_with_ai(state: PlanState) -> dict:
        started = time.perf_counter()
        messages = state["messages"]

        def read_all() -> list:
            with ThreadPoolExecutor(max_workers=4) as pool:
                return list(pool.map(lambda m: read_with_model(tools.model, m, factory), messages))

        try:
            readings = unless_overtaken(read_all, tools.something_newer)
        except Overtaken:
            return {"overtaken": True}
        checked = [decide(m, factory, read_with_rules(m, factory), r) for m, r in zip(messages, readings)]
        old = [f.heard.fact for c in state.get("checked", []) for f in c.facts if f.heard.used]
        new = [f.heard.fact for c in checked for f in c.facts if f.heard.used]
        return {"checked": checked, "ai_read": True, "facts_changed": old != new, "timings": timed(state, "ai_read", started)}

    def look_ahead(state: PlanState) -> dict:
        started = time.perf_counter()
        outlook = build(factory, state["briefing"], heard_now(state), state.get("probe"))
        return {"outlook": outlook, "timings": timed(state, "look_ahead", started)}

    def buy(state: PlanState) -> dict:
        started = time.perf_counter()
        rules = replace(tools.buying, stock_ahead=False) if "stock_ahead" in state.get("blocked", ()) else tools.buying
        purchases, needs = plan_purchases(state["outlook"], tools.history, rules)
        return {"purchases": purchases, "needs": needs, "timings": timed(state, "buy", started)}

    def schedule(state: PlanState) -> dict:
        started = time.perf_counter()
        try:
            plan, fallback = search(state["outlook"], state["purchases"], tools.search, blocked=state.get("blocked")), False
        except Exception as error:
            plan, fallback = simple_plan(state["outlook"], state["purchases"]), True
            plan.notes.append(f"the search failed ({type(error).__name__}), so this is the simple due date plan")
        return {"plan": plan, "fallback": fallback, "timings": timed(state, "schedule", started)}

    def verify(state: PlanState) -> dict:
        started = time.perf_counter()
        payload = state["plan"].payload()
        problems = check_plan(payload, state["briefing"], factory)
        if not problems:
            problems = check_dry_run(tools.dry_run(payload))
        return {"problems": problems, "timings": timed(state, "verify", started)}

    def fall_back(state: PlanState) -> dict:
        for purchases in (state["purchases"], []):
            plan = simple_plan(state["outlook"], purchases)
            problems = check_plan(plan.payload(), state["briefing"], factory)
            if not problems:
                break
        plan.notes.append("the optimised plan did not pass its checks, so this is the simple due date plan")
        return {"plan": plan, "fallback": True, "problems": [*state["problems"], *problems]}

    def describe(state: PlanState) -> dict:
        started = time.perf_counter()
        facts = [f.heard for c in state.get("checked", []) for f in c.facts if f.heard.used]
        view = build_view(state["outlook"], state["plan"], state["needs"], facts, state.get("before"))
        decisions = [d.as_dict() for d in plan_decisions(state["outlook"], state["plan"], tools.limits, state.get("blocked"))]
        text = template_text(view)
        out = {"view": view, "decisions": decisions, "explanation": text, "explained_by": "code", "timings": timed(state, "describe", started)}
        if tools.publish:
            tools.publish({**state, **out})
        return out

    def explain(state: PlanState) -> dict:
        started = time.perf_counter()
        try:
            text, problem = unless_overtaken(lambda: explain_with_model(tools.model, state["view"]), tools.something_newer)
        except Overtaken:
            return {"overtaken": True}
        notes = [*state.get("notes", [])]
        if problem:
            notes.append(f"AI explanation not used: {problem}")
        out = {"notes": notes, "timings": timed(state, "explain", started)}
        if text:
            out |= {"explanation": text, "explained_by": tools.model.name}
        if tools.publish and text:
            tools.publish({**state, **out})
        return out

    def first_read(state: PlanState) -> str:
        return "read_quickly" if tools.quick_first or tools.model is None or not state.get("messages") else "read_with_ai"

    def after_verify(state: PlanState) -> str:
        return "fall_back" if state["problems"] and not state["fallback"] else "describe"

    def after_describe(state: PlanState) -> str:
        if tools.model is None:
            return END
        if state.get("messages") and not state["ai_read"]:
            return "read_with_ai"
        return "explain"

    def after_ai(state: PlanState) -> str:
        if state.get("overtaken"):
            return END
        return "look_ahead" if state["facts_changed"] or "plan" not in state else "describe"

    graph = StateGraph(PlanState)
    for node in (read_quickly, read_with_ai, look_ahead, buy, schedule, verify, fall_back, describe, explain):
        graph.add_node(node.__name__, node)
    graph.add_conditional_edges(START, first_read, ["read_quickly", "read_with_ai"])
    graph.add_edge("read_quickly", "look_ahead")
    graph.add_edge("look_ahead", "buy")
    graph.add_edge("buy", "schedule")
    graph.add_edge("schedule", "verify")
    graph.add_conditional_edges("verify", after_verify, ["fall_back", "describe"])
    graph.add_edge("fall_back", "describe")
    graph.add_conditional_edges("describe", after_describe, ["read_with_ai", "explain", END])
    graph.add_conditional_edges("read_with_ai", after_ai, ["look_ahead", "describe", END])
    graph.add_edge("explain", END)
    return graph.compile()


def run_flow(flow, state: PlanState) -> PlanState:
    with tracing.observe("replan", input={"day": state["briefing"]["day"], "messages": [m.text for m in state.get("messages", [])]}) as span:
        result = flow.invoke(state, config={"recursion_limit": 30, **tracing.graph_config()})
        if span is not None:
            span.update(output={"explanation": result.get("explanation"), "problems": result.get("problems"), "timings": result.get("timings")})
    return result
