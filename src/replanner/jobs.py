from psycopg.types.json import Jsonb

MAX_ATTEMPTS = 3


def add_replan(conn, trigger: str, delay_seconds: float = 0) -> None:
    conn.execute(
        "insert into jobs (kind, payload, run_after) values ('replan', %s, now() + make_interval(secs => %s))"
        " on conflict (kind) where status = 'waiting' and kind = 'replan' do update set payload = jobs.payload || excluded.payload",
        (Jsonb({"trigger": trigger}), delay_seconds),
    )


def waiting(conn) -> bool:
    return conn.execute("select exists (select 1 from jobs where status = 'waiting' and run_after <= now()) as yes").fetchone()["yes"]


def take(conn) -> dict | None:
    return conn.execute(
        "update jobs set status = 'running', attempts = attempts + 1, started_at = now() where id = ("
        " select id from jobs where status = 'waiting' and run_after <= now() order by run_after limit 1 for update skip locked"
        ") returning *"
    ).fetchone()


def finish(conn, job: dict, error: str = "") -> None:
    if not error:
        conn.execute("update jobs set status = 'done', finished_at = now(), error = '' where id = %s", (job["id"],))
    else:
        conn.execute("update jobs set status = 'failed', finished_at = now(), error = %s where id = %s", (error[:500], job["id"]))
        waiting = conn.execute("select 1 from jobs where kind = 'replan' and status = 'waiting'").fetchone()
        if job["attempts"] < MAX_ATTEMPTS and not waiting:
            conn.execute(
                "insert into jobs (kind, payload, attempts, run_after) values (%s, %s, %s, now() + make_interval(secs => %s))",
                (job["kind"], Jsonb(job["payload"]), job["attempts"], 2 ** job["attempts"]),
            )


def release_stuck(conn) -> int:
    return conn.execute("update jobs set status = 'failed', error = 'the worker stopped while doing this', finished_at = now() where status = 'running'").rowcount
