import hashlib
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from replanner import db, jobs
from replanner.ai.checks import CheckedMessage
from replanner.ai.flow import Tools, build_flow, run_flow
from replanner.ai.model import Model
from replanner.ai.reader import Message
from replanner.core.decisions import ApprovalLimits, blocked_by
from replanner.core.demand import DemandHistory, usual_slip
from replanner.core.facts import Fact, HeardFact
from replanner.core.factory import Factory
from replanner.core.optimiser import SearchRules
from replanner.core.outlook import read_probe
from replanner.core.validate import check_plan
from replanner.core.view import compare
from replanner.settings import Settings
from replanner.simulator_client import SimulatorClient, SimulatorError

FACT = TypeAdapter(Fact)


class DeskError(Exception):
    pass


def without_clock(briefing: dict) -> dict:
    return {k: v for k, v in briefing.items() if k != "clock"}


def basis_of(briefing: dict, known: list[HeardFact], blocked: set[str]) -> str:
    parts = [without_clock(briefing), [[h.message_id, h.status, h.fact.model_dump()] for h in known], sorted(blocked)]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


@dataclass
class Now:
    run_id: int
    briefing: dict


class Desk:
    def __init__(self, config: Settings, simulator: SimulatorClient | None = None, model: Model | None = None):
        self.config = config
        self.simulator = simulator or SimulatorClient(config.sim_url)
        self.model = model
        self.history = DemandHistory.read(config.history_dir / "orders_history.csv")
        self.slip = usual_slip(config.history_dir / "supplier_history.csv")
        self.factories: dict[int, Factory] = {}
        self.sending = threading.Lock()

    def connect(self):
        return db.transaction(self.config.database_url)

    def touch(self, conn) -> None:
        conn.execute("update live_state set changed = changed + 1 where id = 1")
        conn.execute("notify desk_changed")

    def factory(self, run_id: int) -> Factory:
        if run_id not in self.factories:
            with self.connect() as conn:
                row = conn.execute("select master from factory_runs where id = %s", (run_id,)).fetchone()
            self.factories[run_id] = Factory.from_master(row["master"])
        return self.factories[run_id]

    def start_run(self, conn, briefing: dict) -> int:
        conn.execute("update factory_runs set active = false where active")
        row = conn.execute(
            "insert into factory_runs (first_day, master) values (%s, %s) returning id", (briefing["day"], Jsonb(self.simulator.master()))
        ).fetchone()
        return row["id"]

    def is_new_run(self, conn, run: dict | None, briefing: dict) -> bool:
        if run is None:
            return True
        day = briefing["day"]
        known = conn.execute(
            "select (select coalesce(max(day), 0) from plans where run_id = %(run)s) as planned,"
            " (select coalesce(max(day), 0) from day_results where run_id = %(run)s) as finished,"
            " exists (select 1 from plans where run_id = %(run)s and day = %(day)s and status = 'sent') as sent_today",
            {"run": run["id"], "day": day},
        ).fetchone()
        if day < known["planned"] or day <= known["finished"]:
            return True
        if known["sent_today"] and not briefing["clock"]["plan_submitted_today"]:
            return True
        for m in briefing["inbox"]:
            row = conn.execute("select body from messages where run_id = %s and message_id = %s", (run["id"], m["id"])).fetchone()
            if row and row["body"] != m["text"]:
                return True
        return False

    def sync(self) -> tuple[Now, int]:
        briefing = self.simulator.briefing()
        with self.connect() as conn:
            run = conn.execute("select * from factory_runs where active order by id desc limit 1 for update").fetchone()
            run_id = self.start_run(conn, briefing) if self.is_new_run(conn, run, briefing) else run["id"]
            added = 0
            for m in briefing["inbox"]:
                added += conn.execute(
                    "insert into messages (run_id, message_id, day, sender, channel, body) values (%s, %s, %s, %s, %s, %s) on conflict do nothing",
                    (run_id, m["id"], m["day"], m["from_"], m["channel"], m["text"]),
                ).rowcount
            missed = conn.execute("update plans set status = 'missed' where run_id = %s and day < %s and status = 'ready'", (run_id, briefing["day"])).rowcount
            conn.execute("update decisions set status = 'expired' where run_id = %s and day < %s and status = 'pending'", (run_id, briefing["day"]))
            new_cost = self.record_cost(conn, run_id, briefing["day"] - 1)
            if added or missed or new_cost:
                self.touch(conn)
        return Now(run_id, briefing), added

    def known_facts(self, conn, run_id: int) -> list[HeardFact]:
        rows = conn.execute("select * from facts where run_id = %s order by heard_day, message_id, id", (run_id,)).fetchall()
        return [HeardFact(fact=FACT.validate_python(r["fact"]), heard_day=r["heard_day"], message_id=r["message_id"], status=r["status"]) for r in rows]

    def tools(self, now: Now, publish, with_model: bool = True) -> Tools:
        return Tools(
            factory=self.factory(now.run_id),
            history=self.history,
            dry_run=self.simulator.dry_run,
            model=self.model if with_model else None,
            search=SearchRules(seconds=self.config.plan_seconds, slip=self.slip),
            limits=ApprovalLimits(self.config.approve_expedite_above, self.config.approve_overtime_above, self.config.approve_spend_above),
            publish=publish,
            something_newer=self.something_newer if with_model else None,
        )

    def something_newer(self) -> bool:
        with self.connect() as conn:
            return jobs.waiting(conn)

    def replan(self, trigger: str, extra_blocked: set[str] | None = None, with_model: bool = True, noticed: datetime | None = None) -> int | None:
        noticed = noticed or datetime.now(timezone.utc)
        now, _ = self.sync()
        if now.briefing["finished"]:
            return None
        day = now.briefing["day"]
        with self.connect() as conn:
            unread = conn.execute(
                "select * from messages m where run_id = %s and read_by not like 'AI%%' and day >= %s"
                " and not exists (select 1 from facts f where f.run_id = m.run_id and f.message_id = m.message_id and f.reviewed_by is not null) order by message_id",
                (now.run_id, day - 1),
            ).fetchall()
            every_fact = self.known_facts(conn, now.run_id)
            known = [h for h in every_fact if h.message_id not in {m["message_id"] for m in unread}]
            declined = conn.execute("select * from decisions where run_id = %s and day = %s and status = 'declined'", (now.run_id, day)).fetchall()
            previous = conn.execute("select id, day, status, basis, view from plans where run_id = %s order by day desc, version desc limit 1", (now.run_id,)).fetchone()
        blocked = blocked_by(declined) | (extra_blocked or set())
        nothing_to_read = not unread or self.model is None or not with_model
        if previous and previous["day"] == day and previous["status"] in ("ready", "sent") and nothing_to_read:
            if previous["basis"] == basis_of(now.briefing, every_fact, blocked):
                return previous["id"]
        published: dict = {"noticed": noticed}

        def publish(state: dict) -> None:
            self.publish(now, trigger, state, published)

        flow = build_flow(self.tools(now, publish, with_model))
        run_flow(
            flow,
            {
                "briefing": now.briefing,
                "probe": read_probe(self.simulator.dry_run({"day": day})),
                "messages": [Message(m["message_id"], m["day"], m["sender"], m["channel"], m["body"]) for m in unread],
                "known": known,
                "blocked": blocked,
                "before": previous["view"] if previous else None,
            },
        )
        return published.get("id")

    def what_if(self, fact: Fact) -> dict:
        briefing = self.simulator.briefing()
        with self.connect() as conn:
            run = conn.execute("select id from factory_runs where active order by id desc limit 1").fetchone()
            plan = conn.execute("select day, view from plans where run_id = %s order by day desc, version desc limit 1", (run["id"],)).fetchone()
            known = self.known_facts(conn, run["id"])
        if plan is None or plan["day"] != briefing["day"]:
            raise DeskError("Today's plan is still being made. Ask again in a moment.")
        imagined = HeardFact(fact=fact, heard_day=briefing["day"], message_id="what if", status="active")
        flow = build_flow(self.tools(Now(run["id"], briefing), None, with_model=False))
        state = {"briefing": briefing, "probe": read_probe(self.simulator.dry_run({"day": briefing["day"]})), "known": [*known, imagined], "before": plan["view"]}
        return compare(plan["view"], run_flow(flow, state)["view"])

    def save_reading(self, conn, run_id: int, checked: CheckedMessage, by_ai: bool) -> None:
        message = checked.message
        reader = ("AI and rules" if not checked.model_error else "rules") if by_ai else "rules"
        conn.execute(
            "update messages set suspicious = %s, notes = %s, read_by = %s, read_seconds = %s where run_id = %s and message_id = %s",
            (checked.suspicious, Jsonb(checked.notes), reader, checked.seconds, run_id, message.id),
        )
        reviewed = conn.execute("select 1 from facts where run_id = %s and message_id = %s and reviewed_by is not null", (run_id, message.id)).fetchone()
        if reviewed:
            return
        conn.execute("delete from facts where run_id = %s and message_id = %s", (run_id, message.id))
        for f in checked.facts:
            conn.execute(
                "insert into facts (run_id, message_id, heard_day, fact, status, source, quote, reasons) values (%s, %s, %s, %s, %s, %s, %s, %s)",
                (run_id, message.id, f.heard.heard_day, Jsonb(f.heard.fact.model_dump()), f.heard.status, f.source, f.quote, Jsonb(f.reasons)),
            )

    def publish(self, now: Now, trigger: str, state: dict, published: dict) -> None:
        plan, day = state["plan"], now.briefing["day"]
        with self.connect() as conn:
            run = conn.execute("select id from factory_runs where active order by id desc limit 1 for update").fetchone()
            latest = conn.execute("select (clock->>'day')::int as day from live_state where id = 1").fetchone()["day"]
            if run["id"] != now.run_id or (latest or day) > day:
                return
            for checked in state.get("checked", []):
                self.save_reading(conn, now.run_id, checked, state.get("ai_read", False))
            if published.get("plan") is plan:
                conn.execute(
                    "update plans set explanation = %s, explained_by = %s, notes = %s, timings = %s where id = %s",
                    (state["explanation"], state["explained_by"], Jsonb([*plan.notes, *state.get("notes", [])]), Jsonb({**state["timings"], "ready_after": published["ready_after"]}), published["id"]),
                )
                self.touch(conn)
                return
            if conn.execute("select 1 from plans where run_id = %s and day = %s and status = 'sent'", (now.run_id, day)).fetchone():
                return
            published["ready_after"] = round((datetime.now(timezone.utc) - published["noticed"]).total_seconds(), 2)
            conn.execute("update plans set status = 'replaced' where run_id = %s and status = 'ready'", (now.run_id,))
            version = conn.execute("select coalesce(max(version), 0) + 1 as v from plans where run_id = %s and day = %s", (now.run_id, day)).fetchone()["v"]
            row = conn.execute(
                "insert into plans (run_id, day, version, trigger, basis, payload, view, explanation, explained_by, notes, problems, fallback, timings)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
                (
                    now.run_id,
                    day,
                    version,
                    trigger if "id" not in published else "the AI corrected a message",
                    basis_of(now.briefing, self.known_facts(conn, now.run_id), set(state.get("blocked", ()))),
                    Jsonb(plan.payload()),
                    Jsonb(state["view"]),
                    state["explanation"],
                    state["explained_by"],
                    Jsonb([*plan.notes, *state.get("notes", [])]),
                    Jsonb(state["problems"]),
                    state["fallback"],
                    Jsonb({**state["timings"], "ready_after": published["ready_after"]}),
                ),
            ).fetchone()
            published["plan"], published["id"] = plan, row["id"]
            self.save_decisions(conn, now.run_id, day, state["decisions"])
            self.touch(conn)

    def save_decisions(self, conn, run_id: int, day: int, decisions: list[dict]) -> None:
        keys = [d["key"] for d in decisions]
        conn.execute(
            "update decisions set status = 'expired' where run_id = %s and day = %s and status in ('pending', 'approved') and not (key = any(%s))", (run_id, day, keys)
        )
        for d in decisions:
            conn.execute(
                "insert into decisions (run_id, day, key, kind, title, detail, amount) values (%s, %s, %s, %s, %s, %s, %s)"
                " on conflict (run_id, key) do update set title = excluded.title, detail = excluded.detail, amount = excluded.amount,"
                " decided_by = case when decisions.status = 'approved' and excluded.amount <= decisions.amount * 1.1 then decisions.decided_by end,"
                " decided_at = case when decisions.status = 'approved' and excluded.amount <= decisions.amount * 1.1 then decisions.decided_at end,"
                " status = case when decisions.status = 'approved' and excluded.amount <= decisions.amount * 1.1 then 'approved' else 'pending' end",
                (run_id, day, d["key"], d["kind"], d["title"], d["detail"], d["amount"]),
            )

    def send(self, plan_id: int, actor: str, leave_out: bool = False) -> dict:
        with self.sending:
            with self.connect() as conn:
                plan = conn.execute("select * from plans where id = %s", (plan_id,)).fetchone()
                pending = self.pending(conn, plan["run_id"], plan["day"]) if plan else []
            if plan is None or plan["status"] != "ready":
                raise DeskError("This plan has been replaced by a newer one. Look at the latest plan first.")
            if pending:
                if not leave_out:
                    raise DeskError("Some items still need a yes or no before this plan can be sent.")
                new_id = self.replan("sent without the items nobody approved", blocked_by(pending), with_model=False)
                with self.connect() as conn:
                    plan = conn.execute("select * from plans where id = %s", (new_id,)).fetchone()
                    if plan is None or self.pending(conn, plan["run_id"], plan["day"]):
                        raise DeskError("The plan still holds items nobody approved, so it was not sent.")
            briefing = self.simulator.briefing()
            problems = check_plan(plan["payload"], briefing, self.factory(plan["run_id"]))
            if problems:
                raise DeskError(f"The plan did not pass its last check: {problems[0]}")
            try:
                result = self.simulator.send(plan["payload"])
            except SimulatorError as error:
                raise DeskError(f"The factory did not take the plan: {error}") from error
            with self.connect() as conn:
                conn.execute("update plans set status = 'sent', sent_at = now(), sent_by = %s where id = %s", (actor, plan["id"]))
                self.touch(conn)
            return result

    def pending(self, conn, run_id: int, day: int) -> list[dict]:
        return conn.execute("select * from decisions where run_id = %s and day = %s and status = 'pending' order by amount desc", (run_id, day)).fetchall()

    def record_cost(self, conn, run_id: int, day: int) -> bool:
        if day < 1 or conn.execute("select 1 from day_results where run_id = %s and day = %s", (run_id, day)).fetchone():
            return False
        report = self.simulator.report()
        conn.execute(
            "insert into day_results (run_id, day, plan_id, cost, report) values"
            " (%(run)s, %(day)s, (select id from plans where run_id = %(run)s and day = %(day)s and status = 'sent' limit 1), %(cost)s, %(report)s)"
            " on conflict do nothing",
            {"run": run_id, "day": day, "cost": report["total_cost"], "report": Jsonb(report)},
        )
        return True

    def decide(self, decision_id: int, approve: bool, actor: str) -> dict:
        with self.connect() as conn:
            row = conn.execute(
                "update decisions set status = %s, decided_by = %s, decided_at = now() where id = %s and status = 'pending' returning *",
                ("approved" if approve else "declined", actor, decision_id),
            ).fetchone()
            if row is None:
                raise DeskError("Someone has already decided this, or it is from an older plan.")
            if not approve:
                jobs.add_replan(conn, f"{actor} said no to: {row['title']}")
            self.touch(conn)
            return row

    def review_fact(self, fact_id: int, accept: bool, actor: str) -> dict:
        with self.connect() as conn:
            old = conn.execute("select * from facts where id = %s for update", (fact_id,)).fetchone()
            if old is None:
                raise DeskError("This fact was read again in the meantime. Look at the latest reading first.")
            new = "active" if accept else "rejected"
            conn.execute("update facts set status = %s, reviewed_by = %s, reviewed_at = now() where id = %s", (new, actor, fact_id))
            was_used, is_used = old["status"] in ("active", "check"), accept
            if was_used != is_used:
                jobs.add_replan(conn, f"{actor} {'confirmed' if accept else 'rejected'} a message fact")
            self.touch(conn)
            return old
