import argparse
import getpass
import logging
import sys
import threading

import psycopg

from replanner import db, settings
from replanner.ai.model import Model
from replanner.desk import Desk


def make_model(config: settings.Settings, log: bool = True) -> Model | None:
    if config.llm_model.lower() in ("", "off", "none"):
        return None
    return Model(config.llm_base_url, config.llm_api_key, config.llm_model, config.llm_timeout, log=log)


def run_setup(args) -> None:
    from replanner.setup_env import create_env

    print(create_env(settings.PROJECT_DIR / ".env.example", settings.PROJECT_DIR / ".env"))


def run_db_upgrade(args) -> None:
    applied = db.upgrade(settings.load().database_url)
    print("applied " + ", ".join(applied) if applied else "the database is up to date")


def run_add_staff(args) -> None:
    from replanner.web import auth

    password = sys.stdin.readline().strip() if args.password_stdin else getpass.getpass("Password (12 characters or more): ")
    if not args.password_stdin and password != getpass.getpass("Again: "):
        raise SystemExit("the two passwords are not the same")
    with db.transaction(settings.load().database_url) as conn:
        try:
            auth.add_staff(conn, args.username, password, args.role, args.name)
        except psycopg.errors.UniqueViolation:
            raise SystemExit(f"{args.username} already exists")
        except ValueError as error:
            raise SystemExit(str(error))
    print(f"added {args.username} as {args.role}")


def make_worker():
    from replanner.worker import Worker

    config = settings.load()
    return Worker(Desk(config, model=make_model(config)))


def run_worker(args) -> None:
    make_worker().run()


def serve(host: str, port: int) -> None:
    import uvicorn

    from replanner.web.app import create_app

    uvicorn.run(create_app(model=make_model(settings.load())), host=host, port=port, log_level="warning", timeout_graceful_shutdown=3)


def run_web(args) -> None:
    serve(args.host, args.port)


def run_start(args) -> None:
    db.upgrade(settings.load().database_url)
    threading.Thread(target=make_worker().run, daemon=True).start()
    print(f"open http://127.0.0.1:{args.port}", flush=True)
    serve(args.host, args.port)


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("replanner").setLevel(logging.INFO)
    parser = argparse.ArgumentParser(prog="replan", description="Production and buying plans for Kenari Electronics")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("setup", help="make .env with a new database password").set_defaults(run=run_setup)
    commands.add_parser("db-upgrade", help="create or update the database tables").set_defaults(run=run_db_upgrade)

    add = commands.add_parser("add-staff", help="make an account")
    add.add_argument("username")
    add.add_argument("--role", choices=["viewer", "planner", "admin"], default="planner")
    add.add_argument("--name", default="")
    add.add_argument("--password-stdin", action="store_true")
    add.set_defaults(run=run_add_staff)

    for name, run, text in (("start", run_start, "run the web pages and the worker together"), ("web", run_web, "only the web pages")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--host", default="127.0.0.1")
        command.add_argument("--port", type=int, default=8095)
        command.set_defaults(run=run)
    commands.add_parser("worker", help="only the worker that watches the factory and replans").set_defaults(run=run_worker)

    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
