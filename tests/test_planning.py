import pytest

from replanner.ai.flow import simple_plan
from replanner.core.buying import BuyingRules, plan_purchases
from replanner.core.decisions import ApprovalLimits, blocked_by, plan_decisions
from replanner.core.demand import DemandHistory
from replanner.core.facts import Breakdown, HeardFact, SupplierDelay
from replanner.core.optimiser import SearchRules, search
from replanner.core.outlook import build, read_probe
from replanner.core.validate import check_dry_run, check_plan


def heard(fact, day=1, status="active"):
    return HeardFact(fact=fact, heard_day=day, message_id="M1", status=status)


def make(factory, briefing, history_dir, facts=(), probe=None, blocked=None, evaluations=300):
    outlook = build(factory, briefing, list(facts), probe)
    history = DemandHistory.read(history_dir / "orders_history.csv")
    purchases, needs = plan_purchases(outlook, history, BuyingRules())
    return outlook, search(outlook, purchases, SearchRules(evaluations=evaluations, seconds=30), blocked=blocked)


def test_the_twin_counts_the_day_like_the_factory(factory, simulator, history_dir):
    for _ in range(4):
        briefing = simulator.briefing()
        outlook, plan = make(factory, briefing, history_dir, probe=read_probe(simulator.submit({}, True)), evaluations=100)
        result = simulator.submit(plan.payload())
        for station, used in result["capacity_used"].items():
            assert plan.forecast.load.get((briefing["day"], station), 0) == pytest.approx(used["used"], abs=8)
        assert check_dry_run(result) == []


def test_searching_is_never_worse_than_the_due_date_plan(factory, simulator, history_dir):
    briefing = simulator.briefing()
    outlook, plan = make(factory, briefing, history_dir)
    plain = simple_plan(outlook, plan.purchases)
    ours = plan.forecast.late_penalty + plan.forecast.overtime_cost + plan.forecast.expedite_cost
    assert ours <= plain.forecast.late_penalty + plain.forecast.overtime_cost + plain.forecast.expedite_cost


def test_the_same_day_gives_the_same_plan(factory, simulator, history_dir):
    briefing = simulator.briefing()
    assert make(factory, briefing, history_dir)[1].payload() == make(factory, briefing, history_dir)[1].payload()


def test_a_breakdown_lowers_capacity_until_it_is_over(factory, simulator):
    briefing = simulator.briefing()
    briefing["station_status"]["S2"] = "DOWN"
    outlook = build(factory, briefing, [heard(Breakdown(station="S2", from_day=1, days=2, loss_share=1))])
    assert [outlook.capacity["S2", d] for d in (1, 2, 3)] == [0, 0, 480]


def test_a_station_the_factory_says_is_up_is_believed_over_the_message(factory, simulator):
    outlook = build(factory, simulator.briefing(), [heard(Breakdown(station="S2", from_day=1, days=2, loss_share=1))])
    assert outlook.capacity["S2", 2] == 480
    assert any("earlier than the message said" in s for s in outlook.surprises)


def test_a_stop_from_tomorrow_is_kept_while_the_station_is_up_today(factory, simulator):
    outlook = build(factory, simulator.briefing(), [heard(Breakdown(station="S2", from_day=2, days=2, loss_share=1))])
    assert [outlook.capacity["S2", d] for d in (1, 2, 3, 4)] == [480, 0, 0, 480]


def test_a_fact_nobody_confirmed_changes_nothing(factory, simulator):
    fact = Breakdown(station="S2", from_day=1, days=2, loss_share=1)
    outlook = build(factory, simulator.briefing(), [heard(fact, status="needs_review"), heard(fact, status="rejected")])
    assert outlook.capacity["S2", 1] == 480


def test_a_delay_moves_only_deliveries_in_its_window(factory, simulator):
    briefing = simulator.briefing()
    supplier = briefing["purchase_orders"][0]["supplier"]
    delay = SupplierDelay(supplier=supplier, arrival_from=1, arrival_to=6, delay_days=3)
    outlook = build(factory, briefing, [heard(delay)])
    for p in outlook.purchases:
        late = p.supplier == supplier and p.promised <= 6
        assert p.expected - p.promised == (3 if late else 0)


def test_checks_refuse_a_wrong_plan(factory, simulator):
    briefing = simulator.briefing()
    order = briefing["orders"][0]
    station = factory.products[order["product"]].route[0]
    good = {"day": 1, "runs": [{"station": station, "order": order["id"], "qty": 5}], "overtime": {"S1": 60}, "purchases": []}
    assert check_plan(good, briefing, factory) == []
    wrong = [
        {**good, "day": 2},
        {**good, "runs": [{"station": station, "order": "O9999", "qty": 5}]},
        {**good, "runs": [{"station": station, "order": order["id"], "qty": -5}]},
        {**good, "runs": [{"station": station, "order": order["id"], "qty": order["qty"] * 3}]},
        {**good, "overtime": {"S1": 999}},
        {**good, "purchases": [{"material": "IC-WIFI", "supplier": "SOMEONE", "qty": 500}]},
        {**good, "purchases": [{"material": "IC-WIFI", "supplier": "PACIFIC-ASIA", "qty": 1}]},
        {**good, "purchases": [{"material": "IC-WIFI", "supplier": "PACIFIC-ASIA", "qty": 5_000_000}]},
    ]
    for plan in wrong:
        assert check_plan(plan, briefing, factory), plan


def test_expensive_steps_need_a_person_and_can_be_left_out(factory, simulator, history_dir):
    briefing = simulator.briefing()
    limits = ApprovalLimits(expedite_rm=1, overtime_rm=1, spend_rm=1)
    outlook, plan = make(factory, briefing, history_dir)
    decisions = [d.as_dict() for d in plan_decisions(outlook, plan, limits)]
    assert any(d["kind"] == "spend" for d in decisions)
    blocked = blocked_by(decisions)
    outlook, plan = make(factory, briefing, history_dir, blocked=blocked)
    assert not plan.overtime or "overtime" not in blocked
    assert not {p.material for p in plan.purchases if p.expedite} & blocked
    assert all(d.kind != "spend" for d in plan_decisions(outlook, plan, limits, blocked))
