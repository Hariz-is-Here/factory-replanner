import logging
import threading
import time

import httpx
from psycopg.types.json import Jsonb

from replanner import jobs
from replanner.desk import Desk, DeskError, without_clock
from replanner.simulator_client import SimulatorError

log = logging.getLogger("replanner.worker")
POLL_SECONDS = 2.0


def what_changed(old: dict | None, new: dict) -> str:
    if old is None:
        return "the desk started"
    if new["day"] != old["day"]:
        return "new day" if new["day"] > old["day"] else "the factory was restarted"
    if len(new["inbox"]) != len(old["inbox"]):
        return "new message"
    keep = ("id", "qty", "due")
    if [[o[k] for k in keep] for o in new["orders"]] != [[o[k] for k in keep] for o in old["orders"]]:
        return "an order changed"
    if new["station_status"] != old["station_status"]:
        return "a station changed"
    return "stock or deliveries changed" if without_clock(new) != without_clock(old) else ""


class Worker:
    def __init__(self, desk: Desk):
        self.desk = desk
        self.stop = threading.Event()
        self.look_now = threading.Event()
        self.job_waiting = threading.Event()
        self.seen: dict | None = None

    def listen(self) -> None:
        while not self.stop.is_set():
            try:
                for name, _ in self.desk.simulator.events():
                    if self.stop.is_set():
                        return
                    if name != "hello":
                        self.look_now.set()
            except (httpx.HTTPError, ValueError):
                pass
            except Exception:
                log.exception("listening to the factory failed")
            self.stop.wait(3)

    def watch(self) -> None:
        while not self.stop.is_set():
            try:
                self.look()
            except SimulatorError as error:
                self.record({}, False, str(error))
            except Exception:
                log.exception("watching the factory failed")
            self.look_now.wait(POLL_SECONDS)
            self.look_now.clear()

    def look(self) -> None:
        briefing = self.desk.simulator.briefing()
        clock = briefing["clock"]
        self.record(clock, True, "")
        trigger = what_changed(self.seen, briefing)
        self.seen = briefing
        if trigger:
            with self.desk.connect() as conn:
                jobs.add_replan(conn, trigger)
            self.job_waiting.set()
        if self.should_send(clock):
            self.send_by_itself(clock["day"])

    def record(self, clock: dict, ok: bool, error: str) -> None:
        with self.desk.connect() as conn:
            before = conn.execute("select simulator_ok, clock->>'day' as day from live_state where id = 1").fetchone()
            conn.execute(
                "update live_state set simulator_ok = %s, simulator_error = %s, worker_seen = now(), clock = case when %s then %s else clock end where id = 1",
                (ok, error, ok, Jsonb(clock)),
            )
            if before["simulator_ok"] != ok or (ok and before["day"] != str(clock.get("day"))):
                self.desk.touch(conn)

    def should_send(self, clock: dict) -> bool:
        left = clock.get("seconds_left_in_day")
        return (
            self.desk.config.send_mode == "auto"
            and clock["mode"] == "auto"
            and not clock["finished"]
            and not clock["plan_submitted_today"]
            and left is not None
            and left <= self.desk.config.send_before_seconds
        )

    def send_by_itself(self, day: int) -> None:
        with self.desk.connect() as conn:
            plan = conn.execute(
                "select p.id from plans p join factory_runs r on r.id = p.run_id where r.active and p.day = %s and p.status = 'ready' order by version desc limit 1", (day,)
            ).fetchone()
        if plan is None:
            return
        try:
            self.desk.send(plan["id"], "sent by itself near the end of the day", leave_out=True)
        except DeskError as error:
            log.warning("could not send the plan: %s", error)

    def run_one(self) -> bool:
        with self.desk.connect() as conn:
            job = jobs.take(conn)
        if job is None:
            return False
        started, error = time.perf_counter(), ""
        try:
            self.desk.replan(job["payload"].get("trigger", "replan"), noticed=job["created_at"])
        except SimulatorError as problem:
            error = str(problem)
        except Exception as problem:
            log.exception("replanning failed")
            error = type(problem).__name__
        with self.desk.connect() as conn:
            jobs.finish(conn, job, error)
        log.info("replan (%s) took %.1f s %s", job["payload"].get("trigger"), time.perf_counter() - started, error)
        return True

    def run(self) -> None:
        with self.desk.connect() as conn:
            jobs.release_stuck(conn)
        for target in (self.listen, self.watch):
            threading.Thread(target=target, daemon=True).start()
        while not self.stop.is_set():
            if not self.run_one():
                self.job_waiting.wait(0.5)
                self.job_waiting.clear()
