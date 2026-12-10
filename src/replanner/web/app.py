import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from replanner import db, jobs, settings
from replanner.ai import assistant
from replanner.ai.model import Model
from replanner.core.view import compare
from replanner.desk import Desk, DeskError
from replanner.simulator_client import SimulatorError
from replanner.web import auth, charts
from replanner.web.limits import RateLimit
from replanner.web.live import LiveUpdates
from replanner.web.snapshot import Snapshot, SnapshotCache

HERE = Path(__file__).parent
COOKIE = "replanner_session"
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}
PAGES = {"ask", "orders", "materials", "stations", "changes", "messages", "results"}


class NotSignedIn(Exception):
    pass


def money(value) -> str:
    return f"{float(value):,.0f}"


def create_app(config: settings.Settings | None = None, desk: Desk | None = None, model: Model | None = None) -> FastAPI:
    config = config or settings.load()
    desk = desk or Desk(config)
    pool = ConnectionPool(
        config.database_url, min_size=2, max_size=12, timeout=5, open=False, kwargs={"row_factory": dict_row, "options": f"-c timezone={db.LOCAL_TIME}"}
    )
    updates = LiveUpdates(config.database_url)
    cache = SnapshotCache(pool, updates)
    sign_in_limit, action_limit, replan_limit, ask_limit = RateLimit(30, 60), RateLimit(60, 60), RateLimit(6, 60), RateLimit(5, 60)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool.open()
        updates.start()
        yield
        updates.stop()
        pool.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.state.updates = updates
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["money"] = money
    templates.env.globals.update(stock_line=charts.stock_line, load_columns=charts.load_columns, cost_columns=charts.cost_columns)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.exception_handler(NotSignedIn)
    def to_signin(request: Request, error: NotSignedIn):
        return RedirectResponse("/signin", status_code=303)

    @app.exception_handler(PoolTimeout)
    @app.exception_handler(psycopg.OperationalError)
    def database_away(request: Request, error: Exception):
        return PlainTextResponse("The database does not answer right now. The last plan sent to the factory still stands. Try again in a moment.", status_code=503)

    def signed_in(request: Request, role: str = "") -> dict:
        token = request.cookies.get(COOKIE)
        user = None
        if token:
            with pool.connection() as conn:
                user = auth.current(conn, token)
        if user is None:
            raise NotSignedIn
        if role and user["role"] != role:
            raise HTTPException(403, f"Only a {role} can do this.")
        return user

    def acting(request: Request, csrf: str, role: str = "planner") -> dict:
        user = signed_in(request, role)
        if csrf != user["csrf"]:
            raise HTTPException(403, "This page was open too long. Load it again.")
        if not action_limit.allow(user["username"]):
            raise HTTPException(429, "Too many actions in a minute. Wait a moment.")
        return user

    def page(request: Request, name: str, **context) -> HTMLResponse:
        user = context.pop("user", None) or signed_in(request)
        if request.headers.get("x-refresh"):
            user["flash"] = ""
        if user["flash"]:
            with pool.connection() as conn:
                auth.set_flash(conn, user, "")
        snapshot = cache.get()
        return templates.TemplateResponse(request, f"{name}.html", {"user": user, "s": snapshot, "v": snapshot.view, "here": name, "send_mode": config.send_mode, **context})

    def done(request: Request, user: dict, text: str, action: str, object_type: str = "", object_id: str = "", detail: dict | None = None) -> RedirectResponse:
        with pool.connection() as conn:
            auth.audit(conn, user["username"], action, object_type, object_id, detail)
            auth.set_flash(conn, user, text)
        cache.forget()
        back = (request.headers.get("referer") or "").rsplit("/", 1)[-1].split("?")[0]
        return RedirectResponse(f"/{back}" if back in PAGES else "/", status_code=303)

    @app.get("/health")
    def health():
        with pool.connection() as conn:
            conn.execute("select 1")
        return {"ok": True, "screens": updates.screens, "live_updates": updates.connected}

    @app.get("/signin", response_class=HTMLResponse)
    def signin_page(request: Request):
        return templates.TemplateResponse(request, "signin.html", {"error": ""})

    @app.post("/signin")
    def signin(request: Request, username: str = Form(...), password: str = Form(...)):
        if not sign_in_limit.allow(request.client.host if request.client else "unknown"):
            return PlainTextResponse("Too many sign in attempts from this address. Wait a minute and try again.", status_code=429)
        with pool.connection() as conn:
            token = auth.sign_in(conn, username, password)
            auth.audit(conn, username.strip().lower(), "sign in" if token else "sign in failed")
        if not token:
            error = f"Wrong username or password, or the account is locked for {auth.LOCK_MINUTES} minutes after {auth.MAX_FAILURES} failed tries."
            return templates.TemplateResponse(request, "signin.html", {"error": error}, status_code=401)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=config.app_base_url.startswith("https"), max_age=auth.SESSION_HOURS * 3600)
        return response

    @app.post("/signout")
    def signout(request: Request, csrf: str = Form("")):
        user = signed_in(request)
        response = RedirectResponse("/signin", status_code=303)
        if csrf == user["csrf"]:
            with pool.connection() as conn:
                auth.sign_out(conn, request.cookies[COOKIE])
                auth.audit(conn, user["username"], "sign out")
            response.delete_cookie(COOKIE)
        return response

    @app.get("/", response_class=HTMLResponse)
    def today(request: Request):
        return page(request, "today")

    @app.get("/orders", response_class=HTMLResponse)
    def orders(request: Request, show: str = "all"):
        return page(request, "orders", show=show)

    @app.get("/materials", response_class=HTMLResponse)
    def materials(request: Request, show: str = "all"):
        return page(request, "materials", show=show)

    @app.get("/stations", response_class=HTMLResponse)
    def stations(request: Request):
        return page(request, "stations")

    @app.get("/messages", response_class=HTMLResponse)
    def messages(request: Request):
        return page(request, "messages")

    @app.get("/results", response_class=HTMLResponse)
    def results(request: Request):
        snapshot: Snapshot = cache.get()
        waits = sorted(p["timings"]["ready_after"] for p in snapshot.plans if "ready_after" in p["timings"])
        costs, before = [], 0.0
        for r in snapshot.results:
            costs.append({"day": r["day"], "cost": float(r["cost"]) - before})
            before = float(r["cost"])
        return page(request, "results", waits=waits, costs=costs)

    @app.get("/changes", response_class=HTMLResponse)
    def changes(request: Request, plan: int | None = None, against: int | None = None):
        user = signed_in(request)
        snapshot: Snapshot = cache.get()
        ids = [p["id"] for p in snapshot.plans]
        new_id = plan if plan in ids else (ids[0] if ids else None)
        older = [p for p in snapshot.plans if new_id and p["id"] < new_id]
        old_id = against if against in [p["id"] for p in older] else (older[0]["id"] if older else None)
        with pool.connection() as conn:
            rows = {r["id"]: r for r in conn.execute("select * from plans where id = any(%s)", ([i for i in (new_id, old_id) if i],)).fetchall()}
        new, old = rows.get(new_id), rows.get(old_id)
        difference = compare(old["view"], new["view"]) if new and old else None
        return page(request, "changes", user=user, new=new, old=old, older=older, difference=difference)

    @app.post("/decide/{decision_id}")
    def decide(request: Request, decision_id: int, answer: str = Form(...), csrf: str = Form("")):
        user = acting(request, csrf)
        try:
            row = desk.decide(decision_id, answer == "yes", user["username"])
            text = f"Approved: {row['title']}." if answer == "yes" else f"Declined: {row['title']}. A new plan without it is on its way."
        except DeskError as error:
            text = str(error)
        return done(request, user, text, f"answered {answer}", "decision", str(decision_id))

    @app.post("/facts/{fact_id}")
    def review(request: Request, fact_id: int, answer: str = Form(...), csrf: str = Form("")):
        user = acting(request, csrf)
        try:
            desk.review_fact(fact_id, answer == "yes", user["username"])
            text = "Noted. The plan uses it now." if answer == "yes" else "Noted. The plan does not use it."
        except DeskError as error:
            text = str(error)
        return done(request, user, text, f"fact {answer}", "fact", str(fact_id))

    @app.post("/send/{plan_id}")
    def send(request: Request, plan_id: int, leave_out: str = Form(""), csrf: str = Form("")):
        user = acting(request, csrf)
        try:
            desk.send(plan_id, user["username"], leave_out=leave_out == "yes")
            text = "The plan went to the factory."
        except (DeskError, SimulatorError) as error:
            text = str(error)
        return done(request, user, text, "send plan", "plan", str(plan_id), {"result": text})

    @app.post("/replan")
    def replan(request: Request, csrf: str = Form("")):
        user = acting(request, csrf)
        if not replan_limit.allow("everyone"):
            return done(request, user, "A new plan was already asked for several times this minute.", "replan refused")
        with pool.connection() as conn:
            jobs.add_replan(conn, f"asked by {user['username']}")
        return done(request, user, "The factory is being read again. If nothing is different, the plan stays the same.", "ask for a replan")

    @app.get("/ask", response_class=HTMLResponse)
    def ask_page(request: Request):
        user = signed_in(request)
        with pool.connection() as conn:
            asked = conn.execute("select * from questions where staff_id = %s order by id desc limit 10", (user["id"],)).fetchall()
        return page(request, "ask", user=user, asked=asked, model=model)

    @app.post("/ask")
    def ask(request: Request, question: str = Form(..., max_length=400), csrf: str = Form("")):
        user = signed_in(request)
        if csrf != user["csrf"]:
            raise HTTPException(403, "This page was open too long. Load it again.")
        view = cache.get().view
        problem = ""
        if model is None:
            problem = "No AI model is set up, so questions cannot be answered. All the numbers are on the other pages."
        elif not view:
            problem = "There is no plan yet."
        elif not ask_limit.allow(user["username"]):
            problem = "That was five questions in a minute. Wait a moment."
        if problem:
            return done(request, user, problem, "question refused")
        started = time.perf_counter()
        try:
            answer = assistant.ask(model, view, question.strip(), desk.what_if)
        except (DeskError, SimulatorError) as error:
            answer = assistant.Answer(str(error))
        with pool.connection() as conn:
            conn.execute(
                "insert into questions (staff_id, day, question, answer, looked_at, checked, seconds) values (%s, %s, %s, %s, %s, %s, %s)",
                (user["id"], view["day"], question.strip(), answer.text, Jsonb(answer.looked_at), answer.checked, time.perf_counter() - started),
            )
        return RedirectResponse("/ask", status_code=303)

    @app.get("/staff", response_class=HTMLResponse)
    def staff(request: Request):
        user = signed_in(request, "admin")
        with pool.connection() as conn:
            people = conn.execute("select id, username, display_name, role, active, locked_until > now() as locked from staff order by username").fetchall()
            log = conn.execute("select * from audit_log order by id desc limit 60").fetchall()
        return page(request, "staff", user=user, people=people, log=log, roles=auth.ROLES)

    @app.post("/staff")
    def add_staff(request: Request, username: str = Form(...), password: str = Form(...), role: str = Form(...), display_name: str = Form(""), csrf: str = Form("")):
        user = acting(request, csrf, "admin")
        try:
            with pool.connection() as conn:
                auth.add_staff(conn, username, password, role, display_name)
            text = f"Added {username.strip().lower()} as {role}."
        except psycopg.errors.UniqueViolation:
            text = "That username is already used."
        except ValueError as error:
            text = f"Not added: {error}."
        done(request, user, text, "add staff", "staff", username.strip().lower()[:40], {"role": role})
        return RedirectResponse("/staff", status_code=303)

    @app.post("/staff/{staff_id}")
    def switch_staff(request: Request, staff_id: int, active: str = Form(...), csrf: str = Form("")):
        user = acting(request, csrf, "admin")
        if staff_id == user["id"]:
            text = "You cannot switch off your own account."
        else:
            with pool.connection() as conn:
                row = auth.set_active(conn, staff_id, active == "yes")
            text = f"{row['username']} is {'on' if active == 'yes' else 'off'} now." if row else "No such account."
        done(request, user, text, "switch account", "staff", str(staff_id), {"active": active})
        return RedirectResponse("/staff", status_code=303)

    @app.get("/live")
    async def live(request: Request):
        user = await asyncio.to_thread(signed_in, request)
        if updates.screens >= updates.max_screens:
            return JSONResponse({"error": "too many live screens, the page refreshes by itself instead"}, status_code=503)

        def still_allowed() -> bool:
            with pool.connection() as conn:
                return conn.execute("select 1 from sessions where token_hash = %s and expires_at > now()", (user["token_hash"],)).fetchone() is not None

        return StreamingResponse(updates.stream(still_allowed), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    return app
