import re
import secrets
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from replanner import db, settings
from replanner.desk import Desk
from replanner.web import auth
from replanner.web.app import create_app
from replanner.worker import Worker

PASSWORD = secrets.token_urlsafe(12)


@pytest.fixture
def desk(database, line):
    config = replace(settings.load(), database_url=database, plan_seconds=0.3, approve_spend_above=1)
    with db.transaction(database) as conn:
        for role in auth.ROLES:
            auth.add_staff(conn, role, PASSWORD, role)
    desk = Desk(config, simulator=line)
    desk.replan("first")
    Worker(desk).record(line.clock(), True, "")
    return desk


@pytest.fixture
def web(desk):
    with TestClient(create_app(desk.config, desk=desk)) as client:
        yield client


def sign_in(web, username="planner", password=PASSWORD):
    return web.post("/signin", data={"username": username, "password": password})


def csrf_of(page) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page.text)[1]


def test_every_page_needs_a_sign_in(web):
    for path in ("/", "/orders", "/materials", "/stations", "/changes", "/messages", "/results", "/ask", "/staff"):
        assert web.get(path, follow_redirects=False).headers["location"] == "/signin"
    assert web.post("/send/1", follow_redirects=False).headers["location"] == "/signin"


def test_every_page_opens_for_a_planner(web):
    sign_in(web)
    for path in ("/", "/orders", "/orders?show=late", "/materials", "/materials?show=buy", "/stations", "/changes", "/messages", "/results", "/ask"):
        assert web.get(path).status_code == 200, path


def test_an_account_locks_after_five_wrong_passwords(web):
    for _ in range(5):
        assert sign_in(web, password="wrong-password").status_code == 401
    assert sign_in(web).status_code == 401


def test_a_viewer_can_look_but_not_act(web, line):
    csrf = csrf_of(sign_in(web, "viewer"))
    assert web.post("/decide/1", data={"csrf": csrf, "answer": "yes"}).status_code == 403
    assert web.post("/send/1", data={"csrf": csrf, "leave_out": "yes"}).status_code == 403
    assert web.get("/staff").status_code == 403
    assert line.sent == []


def test_an_admin_manages_accounts_but_not_plans(web):
    csrf = csrf_of(sign_in(web, "admin"))
    assert web.post("/send/1", data={"csrf": csrf}).status_code == 403
    page = web.post("/staff", data={"csrf": csrf, "username": "newone", "password": "short", "role": "viewer"})
    assert "Not added" in page.text
    page = web.post("/staff", data={"csrf": csrf, "username": "newone", "password": PASSWORD, "role": "viewer"})
    assert "Added newone" in page.text


def test_a_form_from_another_site_is_refused(web, line):
    sign_in(web)
    assert web.post("/send/1", data={"csrf": "guessed", "leave_out": "yes"}).status_code == 403
    assert line.sent == []


def test_a_planner_approves_and_sends(web, line):
    page = sign_in(web)
    csrf, decision = csrf_of(page), re.search(r'action="/decide/(\d+)"', page.text)[1]
    page = web.post(f"/decide/{decision}", data={"csrf": csrf, "answer": "yes"})
    assert "Approved:" in page.text
    plan = re.search(r'action="/send/(\d+)"', page.text)[1]
    assert "The plan went to the factory." in web.post(f"/send/{plan}", data={"csrf": csrf}).text
    assert len(line.sent) == 1


def test_message_text_is_shown_as_text(web, desk, line):
    line.local.sim.inject({"type": "noise", "message": {"from": "unknown", "channel": "Email", "text": "<script>alert(1)</script>"}})
    desk.replan("new message")
    sign_in(web)
    page = web.get("/messages")
    assert "&lt;script&gt;" in page.text and "<script>alert" not in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]


def test_switching_an_account_off_ends_its_session(web, desk):
    sign_in(web)
    with desk.connect() as conn:
        staff_id = conn.execute("select id from staff where username = 'planner'").fetchone()["id"]
        auth.set_active(conn, staff_id, False)
    assert web.get("/", follow_redirects=False).headers["location"] == "/signin"


def test_asking_without_a_model_says_so(web):
    csrf = csrf_of(sign_in(web, "viewer"))
    assert "No AI model is set up" in web.post("/ask", data={"csrf": csrf, "question": "Why?"}).text
