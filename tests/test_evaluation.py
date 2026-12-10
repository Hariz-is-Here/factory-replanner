import json

import pytest
from conftest import FakeModel

from replanner.core.optimiser import SearchRules
from replanner.evaluation import report
from replanner.evaluation.load import load_test
from replanner.evaluation.play import play
from replanner.evaluation.reading import ASKED, MISSED, RIGHT, WRONG, score
from replanner.evaluation.scenarios import make_scenario
from test_web import PASSWORD, desk, web


@pytest.fixture
def short(monkeypatch, tmp_path):
    monkeypatch.setattr(report, "RESULTS", tmp_path)
    monkeypatch.setattr(report, "load_scenario", lambda name: make_scenario(7, 1, days=18))
    monkeypatch.setattr(report, "play", lambda scenario, **options: play(scenario, search=SearchRules(evaluations=20, seconds=5), **options))
    return tmp_path


def test_a_wrong_fact_that_is_used_counts_worst():
    expect = {"kind": "breakdown", "station": "S2", "days": 2}
    assert score(expect, [{"kind": "breakdown", "station": "S2", "days": 2}], []) == RIGHT
    assert score(expect, [{"kind": "breakdown", "station": "S2", "days": 9}], []) == WRONG
    assert score(expect, [], [{"kind": "breakdown"}]) == ASKED
    assert score(expect, [], []) == MISSED
    assert (score(None, [], []), score(None, [{}], [])) == (RIGHT, WRONG)


def test_the_message_set_is_complete():
    items = json.loads(report.MESSAGES.read_text(encoding="utf-8"))
    assert len(items) >= 30 and all({"day", "sender", "text", "expect"} <= set(i) for i in items)


def test_the_cost_table_is_written(short):
    rows = report.compare_costs(["any"], tell=lambda line: None)
    assert [r["way"] for r in rows][:2] == ["baseline", "planner"]
    assert (short / "costs.json").exists()


def test_explanations_are_counted(short):
    model = FakeModel({"read-message": {"facts": [], "asks_ai_to_act": False}, "explain-plan": {"explanation": "Order O9999 is lost."}})
    out = report.check_explanations(model, "any", tell=lambda line: None)
    assert out["explanations_rejected"] == out["days"] == 18


def test_the_load_test_counts_pages(web):
    result = load_test(lambda: web, "viewer", PASSWORD, planners=2, pages=7)
    assert (result["pages"], result["failed"]) == (14, 0)
