import time

import pytest
from conftest import FakeModel

from replanner.ai.assistant import ask
from replanner.ai.explain import template_text, unsupported, wrong_lateness
from replanner.ai.flow import Overtaken, Tools, build_flow, run_flow, unless_overtaken
from replanner.core.demand import DemandHistory
from replanner.core.optimiser import SearchRules
from replanner.core.outlook import read_probe
from replanner.core.view import compare


@pytest.fixture
def run(factory, simulator, history_dir):
    def go(messages=(), model=None, dry_run=None, publish=None, **tools):
        history = DemandHistory.read(history_dir / "orders_history.csv")
        dry_run = dry_run or (lambda plan: simulator.submit(plan, True))
        flow = build_flow(Tools(factory, history, dry_run, model=model, search=SearchRules(evaluations=60, seconds=20), publish=publish, **tools))
        state = {"briefing": simulator.briefing(), "probe": read_probe(simulator.submit({}, True)), "messages": list(messages), "known": [], "before": None}
        return run_flow(flow, state)

    return go


def test_a_plan_comes_out_without_any_ai(run):
    result = run()
    assert result["problems"] == [] and not result["fallback"]
    assert result["explained_by"] == "code" and result["explanation"]


def test_a_plan_the_factory_would_cut_is_replaced_by_the_simple_one(run):
    result = run(dry_run=lambda plan: {"error": "no"})
    assert result["fallback"] and result["plan"].payload()["runs"]


def test_the_first_plan_is_published_before_the_ai_has_read(run, say):
    published = []
    claims = {"facts": [{"kind": "breakdown", "station": "S2", "days": 3, "quote": "S2 is down"}], "asks_ai_to_act": False}
    model = FakeModel({"read-message": claims, "explain-plan": {"explanation": "S2 is down."}})
    run([say("S2 is down, 2 to 3 days to repair.", day=1)], model, publish=lambda state: published.append(dict(state)))
    assert published[0]["ai_read"] is False
    assert published[-1]["ai_read"] is True


def test_an_ai_that_is_down_changes_nothing(run, say):
    message = say("S2 is down, 2 days to repair.", day=1)
    without = run([message])
    broken = run([message], FakeModel(error="could not reach the AI service"))
    assert broken["plan"].payload() == without["plan"].payload()
    assert "AI explanation not used: could not reach the AI service" in broken["notes"]


def test_an_invented_number_is_never_shown(run):
    result = run(model=FakeModel({"explain-plan": {"explanation": "Order O9999 will be 77 days late."}}))
    assert result["explained_by"] == "code" and "O9999" not in result["explanation"]


def test_slow_ai_work_gives_way_to_something_newer():
    started = time.perf_counter()
    with pytest.raises(Overtaken):
        unless_overtaken(lambda: time.sleep(4), lambda: True)
    assert time.perf_counter() - started < 2


def test_the_explanation_check_knows_what_is_not_in_the_plan():
    facts = ["O0012 (490 GW300, due day 6) finishes on day 7, 1 day late: waiting for IC-MCU2."]
    assert unsupported("O0012 finishes on day 7 because IC-MCU2 is missing.", facts) == []
    wrong = unsupported("O0099 finishes on day 8 with two shifts and IC-WIFI.", facts)
    assert {"8", "two", "O0099", "IC-WIFI", "shifts"} <= set(wrong)
    view = {"orders": [{"id": "O0012", "late_days": 1}]}
    assert wrong_lateness("O0012 is 6 days late.", view) == ["O0012 6 days late"]


def test_money_written_without_a_space_is_still_checked():
    facts = ["Late penalties: 7,000 in the plan now, 7,850 with this trouble. Overtime 294."]
    assert unsupported("Penalties go from RM7,000 to RM7,850 and overtime from RM294 to RM 0.", facts) == ["0"]
    assert unsupported("Penalties go up to RM9,999.", facts) == ["9,999"]


def test_comparing_two_plans_names_what_moved(run):
    view = run()["view"]
    assert compare(view, view)["orders"] == [] and compare(view, view)["buys"] == []
    changed = {**view, "orders": [dict(view["orders"][0], late_days=99, done_day=None), *view["orders"][1:]]}
    (moved,) = compare(view, changed)["orders"]
    assert moved["after"]["id"] == view["orders"][0]["id"]


def call(name, arguments):
    return {"content": "", "tool_calls": [{"id": "1", "type": "function", "function": {"name": name, "arguments": arguments}}]}


def test_the_assistant_answers_from_a_tool(run):
    view = run()["view"]
    order = view["orders"][0]
    model = FakeModel(steps=[call("look_up", '{"id": "%s"}' % order["id"]), {"content": f"{order['id']} is due on day {order['due']}.", "tool_calls": []}])
    answer = ask(model, view, "When is it due?", what_if=None)
    assert answer.checked and answer.text.startswith(order["id"])


def test_the_assistant_hides_an_answer_the_plan_does_not_support(run):
    view = run()["view"]
    model = FakeModel(steps=[call("look_up", '{"id": "S1"}'), {"content": "S1 earns RM 987,654.", "tool_calls": []}])
    answer = ask(model, view, "How is S1?", what_if=None)
    assert not answer.checked and "not shown" in answer.text


def test_what_if_turns_into_a_fact_and_changes_nothing(run):
    asked = []
    view = run()["view"]
    model = FakeModel(steps=[call("what_if", '{"trouble": "station_stops", "name": "s2", "days": 2}'), {"content": "Nothing moves.", "tool_calls": []}])
    ask(model, view, "What if S2 stops?", what_if=lambda fact: asked.append(fact) or compare(view, view))
    assert (asked[0].kind, asked[0].station, asked[0].days, asked[0].from_day) == ("breakdown", "S2", 2, view["day"] + 1)


def test_the_text_without_ai_has_one_point_per_line(run):
    assert len(template_text(run()["view"]).splitlines()) > 2
