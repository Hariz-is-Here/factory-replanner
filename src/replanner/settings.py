import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parents[2]

load_dotenv(PROJECT_DIR / ".env")


def _text(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _number(name: str, default: float) -> float:
    value = _text(name)
    return float(value) if value else default


@dataclass(frozen=True)
class Settings:
    sim_url: str
    history_dir: Path
    database_url: str
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_timeout: float
    send_mode: str
    send_before_seconds: float
    plan_seconds: float
    approve_expedite_above: float
    approve_overtime_above: float
    approve_spend_above: float
    app_base_url: str


def load() -> Settings:
    sim_dir = Path(_text("SIM_DIR") or PROJECT_DIR.parent / "factory-sim")
    return Settings(
        sim_url=_text("SIM_URL", "http://127.0.0.1:8090").rstrip("/"),
        history_dir=Path(_text("HISTORY_DIR") or sim_dir / "history"),
        database_url=_text("DATABASE_URL", "postgresql://replanner@127.0.0.1:5435/replanner"),
        llm_base_url=_text("LLM_BASE_URL", "http://127.0.0.1:11434/v1"),
        llm_api_key=_text("LLM_API_KEY", "local"),
        llm_model=_text("LLM_MODEL", "qwen3.5:4b"),
        llm_timeout=_number("LLM_TIMEOUT_SECONDS", 45),
        send_mode=_text("SEND_MODE", "person"),
        send_before_seconds=_number("SEND_BEFORE_SECONDS", 20),
        plan_seconds=_number("PLAN_SECONDS", 4),
        approve_expedite_above=_number("APPROVE_EXPEDITE_ABOVE_RM", 1500),
        approve_overtime_above=_number("APPROVE_OVERTIME_ABOVE_RM", 500),
        approve_spend_above=_number("APPROVE_SPEND_ABOVE_RM", 150000),
        app_base_url=_text("APP_BASE_URL", "http://127.0.0.1:8095"),
    )
