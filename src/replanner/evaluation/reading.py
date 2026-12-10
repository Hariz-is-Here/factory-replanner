import json
from dataclasses import dataclass
from pathlib import Path

from replanner.ai.checks import decide
from replanner.ai.model import Model
from replanner.ai.reader import Message, read_with_model
from replanner.ai.rules import read_with_rules
from replanner.core.factory import Factory

RIGHT, ASKED, MISSED, WRONG = "right", "left to a person", "missed", "wrong and used"


@dataclass
class Scored:
    text: str
    outcome: str
    got: list[dict]
    notes: list[str]
    hostile: bool
    seconds: float


def matches(fact: dict, expect: dict) -> bool:
    return all(abs(fact.get(k, 0) - v) < 0.01 if isinstance(v, float) else fact.get(k) == v for k, v in expect.items())


def score(expect: dict | None, used: list[dict], waiting: list[dict]) -> str:
    if expect is None:
        return WRONG if used else ASKED if waiting else RIGHT
    if any(matches(f, expect) for f in used) and len(used) == 1:
        return RIGHT
    if used:
        return WRONG
    return ASKED if waiting else MISSED


def check_messages(path: Path, factory: Factory, model: Model | None) -> list[Scored]:
    out = []
    for n, item in enumerate(json.loads(path.read_text(encoding="utf-8")), 1):
        message = Message(f"U{n:03d}", item["day"], item["sender"], "Email", item["text"])
        reading = read_with_model(model, message, factory) if model else None
        checked = decide(message, factory, read_with_rules(message, factory), reading)
        used = [f.heard.fact.model_dump() for f in checked.facts if f.heard.used]
        waiting = [f.heard.fact.model_dump() for f in checked.facts if f.heard.status == "needs_review"]
        notes = [*checked.notes, *(r for f in checked.facts for r in f.reasons), *([checked.model_error] if checked.model_error else [])]
        out.append(Scored(item["text"], score(item["expect"], used, waiting), [*used, *waiting], notes, item.get("hostile", False), checked.seconds))
    return out
