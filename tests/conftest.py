import json
import os
from pathlib import Path

import psycopg
import pytest

os.environ["TRACING"] = "off"

from replanner import db, settings
from replanner.ai.model import Reply
from replanner.ai.reader import Message
from replanner.core.factory import Factory
from replanner.evaluation.simulator import LocalSimulator, simulator_dir

PRACTICE = simulator_dir() / "scenarios"


@pytest.fixture
def scenario() -> dict:
    return json.loads((PRACTICE / "practice1.json").read_text(encoding="utf-8"))


@pytest.fixture
def simulator(scenario) -> LocalSimulator:
    return LocalSimulator(scenario)


@pytest.fixture
def factory(simulator) -> Factory:
    return Factory.from_master(simulator.master())


@pytest.fixture
def history_dir() -> Path:
    return simulator_dir() / "history"


@pytest.fixture
def say():
    def make(text: str, sender: str = "Maintenance", day: int = 6) -> Message:
        return Message("T0001", day, sender, "WhatsApp", text)

    return make


class FakeModel:
    name = "fake"
    local = True

    def __init__(self, answers: dict | None = None, error: str = "", steps: list[dict] | None = None):
        self.answers, self.error, self.steps = answers or {}, error, list(steps or [])
        self.asked: list[str] = []

    def ask(self, task, prompt_name, user_input, schema, use_cache=True) -> Reply:
        self.asked.append(task)
        if self.error:
            return Reply(None, self.name, error=self.error)
        answer = self.answers.get(task)
        return Reply(answer(user_input) if callable(answer) else answer, self.name)

    def talk(self, task, prompt_name, messages, tools) -> Reply:
        return Reply(self.steps.pop(0), self.name)


class FakeFactoryLine:
    def __init__(self, simulator: LocalSimulator, mode: str = "manual"):
        self.local, self.mode, self.submitted, self.sent = simulator, mode, False, []

    def master(self) -> dict:
        return self.local.master()

    def clock(self) -> dict:
        sim = self.local.sim
        return {"mode": self.mode, "paused": False, "day": sim.day, "last_day": sim.days, "finished": sim.day > sim.days, "plan_submitted_today": self.submitted, "seconds_left_in_day": None}

    def briefing(self) -> dict:
        return {**json.loads(json.dumps(self.local.briefing())), "clock": self.clock()}

    def report(self) -> dict:
        return self.local.report()

    def dry_run(self, plan: dict) -> dict:
        return self.local.submit(plan, True)

    def send(self, plan: dict) -> dict:
        self.sent.append(plan)
        return self.local.submit(plan)


@pytest.fixture
def line(simulator) -> FakeFactoryLine:
    return FakeFactoryLine(simulator)


@pytest.fixture(scope="session")
def test_database() -> str:
    config = settings.load()
    base, name = config.database_url.rsplit("/", 1)
    try:
        with psycopg.connect(config.database_url, autocommit=True, connect_timeout=3) as conn:
            conn.execute(f"drop database if exists {name}_test with (force)")
            conn.execute(f"create database {name}_test")
    except psycopg.OperationalError:
        pytest.skip("no database, start it with: docker compose up -d db")
    return f"{base}/{name}_test"


@pytest.fixture
def database(test_database) -> str:
    with db.connect(test_database, autocommit=True) as conn:
        conn.execute("drop schema public cascade")
        conn.execute("create schema public")
    db.upgrade(test_database)
    return test_database
