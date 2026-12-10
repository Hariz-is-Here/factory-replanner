import threading
import time
from dataclasses import dataclass, field

from replanner.core.view import fact_text
from replanner.desk import FACT

STALE_WORKER_SECONDS = 15


@dataclass
class Snapshot:
    clock: dict
    simulator_ok: bool
    simulator_error: str
    worker_ok: bool
    busy: str
    run: dict | None = None
    plan: dict | None = None
    plans: list[dict] = field(default_factory=list)
    decisions: list[dict] = field(default_factory=list)
    messages: list[dict] = field(default_factory=list)
    results: list[dict] = field(default_factory=list)

    @property
    def view(self) -> dict | None:
        return self.plan["view"] if self.plan else None

    @property
    def pending(self) -> list[dict]:
        return [d for d in self.decisions if d["status"] == "pending"]

    @property
    def unclear(self) -> list[dict]:
        return [f for m in self.messages for f in m["facts"] if f["status"] == "needs_review"]


def read_messages(conn, run_id: int) -> list[dict]:
    messages = conn.execute("select * from messages where run_id = %s order by day desc, message_id desc", (run_id,)).fetchall()
    facts: dict[str, list[dict]] = {}
    for row in conn.execute("select * from facts where run_id = %s order by id", (run_id,)).fetchall():
        row["text"] = fact_text(FACT.validate_python(row["fact"]))
        facts.setdefault(row["message_id"], []).append(row)
    return [m | {"facts": facts.get(m["message_id"], [])} for m in messages]


def read(conn) -> Snapshot:
    live = conn.execute("select *, worker_seen > now() - make_interval(secs => %s) as fresh from live_state where id = 1", (STALE_WORKER_SECONDS,)).fetchone()
    job = conn.execute("select status, started_at from jobs where status in ('waiting', 'running') order by status = 'waiting' desc limit 1").fetchone()
    snapshot = Snapshot(live["clock"], live["simulator_ok"], live["simulator_error"], bool(live["fresh"]), "planning" if job else "")
    snapshot.run = conn.execute("select id, started_at, first_day from factory_runs where active order by id desc limit 1").fetchone()
    if snapshot.run is None:
        return snapshot
    run_id = snapshot.run["id"]
    snapshot.plan = conn.execute("select * from plans where run_id = %s order by day desc, version desc limit 1", (run_id,)).fetchone()
    if job and job["status"] == "running" and snapshot.plan and snapshot.plan["created_at"] > job["started_at"]:
        snapshot.busy = "explaining"
    snapshot.plans = conn.execute(
        "select id, day, version, trigger, status, created_at, sent_at, sent_by, fallback, timings, explained_by from plans where run_id = %s order by day desc, version desc limit 200",
        (run_id,),
    ).fetchall()
    if snapshot.plan:
        snapshot.decisions = conn.execute(
            "select * from decisions where run_id = %s and day = %s and status <> 'expired' order by status = 'pending' desc, amount desc", (run_id, snapshot.plan["day"])
        ).fetchall()
    snapshot.messages = read_messages(conn, run_id)
    snapshot.results = conn.execute("select day, cost, report from day_results where run_id = %s order by day", (run_id,)).fetchall()
    return snapshot


class SnapshotCache:
    def __init__(self, pool, updates, seconds: float = 2.0):
        self.pool, self.updates, self.seconds = pool, updates, seconds
        self.lock = threading.Lock()
        self.value: Snapshot | None = None
        self.version = -1
        self.read_at = 0.0

    def get(self) -> Snapshot:
        with self.lock:
            age = time.monotonic() - self.read_at
            if self.value is None or self.version != self.updates.version or age > self.seconds:
                version = self.updates.version
                with self.pool.connection() as conn:
                    self.value = read(conn)
                self.version, self.read_at = version, time.monotonic()
            return self.value

    def forget(self) -> None:
        self.read_at = 0.0
