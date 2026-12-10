from contextlib import contextmanager
from importlib import resources

import psycopg
from psycopg.rows import dict_row

LOCAL_TIME = "Asia/Kuala_Lumpur"


def connect(url: str, **options) -> psycopg.Connection:
    return psycopg.connect(url, row_factory=dict_row, connect_timeout=10, options=f"-c timezone={LOCAL_TIME}", **options)


@contextmanager
def transaction(url: str):
    with connect(url) as conn:
        with conn.transaction():
            yield conn


def upgrade(url: str) -> list[str]:
    folder = resources.files("replanner.db") / "migrations"
    files = sorted((f.name, f.read_text(encoding="utf-8")) for f in folder.iterdir() if f.name.endswith(".sql"))
    applied = []
    with connect(url) as conn:
        conn.execute("create table if not exists schema_migrations (name text primary key, applied_at timestamptz not null default now())")
        conn.commit()
        done = {row["name"] for row in conn.execute("select name from schema_migrations")}
        for name, sql in files:
            if name in done:
                continue
            with conn.transaction():
                conn.execute(sql)
                conn.execute("insert into schema_migrations (name) values (%s)", (name,))
            applied.append(name)
    return applied
