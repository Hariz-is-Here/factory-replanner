import json
from dataclasses import dataclass, field

from replanner.ai.model import Model
from replanner.core.factory import Factory

PROMPT = "read-message-v1"
KINDS = ["breakdown", "past_breakdown", "bom_change", "supplier_delay", "quality_hold", "yield_drop", "order_change"]
MAX_MESSAGE = 1200


def _maybe(kind: str) -> dict:
    return {"type": [kind, "null"]}


FIELDS = {
    "station": _maybe("string"),
    "product": _maybe("string"),
    "material": _maybe("string"),
    "old_material": _maybe("string"),
    "new_material": _maybe("string"),
    "supplier": _maybe("string"),
    "order_id": _maybe("string"),
    "qty": _maybe("number"),
    "from_day": _maybe("integer"),
    "to_day": _maybe("integer"),
    "days": _maybe("number"),
    "loss_percent": _maybe("number"),
    "scrap_percent": _maybe("number"),
}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["asks_ai_to_act", "facts"],
    "properties": {
        "asks_ai_to_act": {"type": "boolean"},
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", *FIELDS, "sure", "quote"],
                "properties": {
                    "kind": {"type": "string", "enum": KINDS},
                    **FIELDS,
                    "sure": {"type": "string", "enum": ["firm", "estimate"]},
                    "quote": {"type": "string"},
                },
            },
        },
    },
}


def short_schema() -> dict:
    schema = json.loads(json.dumps(SCHEMA))
    item = schema["properties"]["facts"]["items"]
    item["required"] = ["kind", "sure", "quote"]
    for name in FIELDS:
        item["properties"][name] = {"type": item["properties"][name]["type"][0]}
    return schema


@dataclass
class Message:
    id: str
    day: int
    sender: str
    channel: str
    text: str


@dataclass
class Reading:
    claims: list[dict] = field(default_factory=list)
    asks_to_act: bool = False
    source: str = "rules"
    seconds: float = 0.0
    error: str = ""


def message_input(message: Message, factory: Factory) -> str:
    calendar = {d: text for d, text in factory.calendar.items() if message.day - 2 <= d <= message.day + 16}
    context = {
        "today": f"Day {message.day} ({factory.date_of(message.day)})",
        "calendar": {f"Day {d}": text for d, text in calendar.items()},
        "stations": {s.id: s.name for s in factory.stations.values()},
        "products": {p.id: p.name for p in factory.products.values()},
        "materials": {m.id: m.name for m in factory.materials.values()},
        "suppliers": factory.suppliers,
    }
    return (
        json.dumps(context, ensure_ascii=False)
        + f"\n\nMessage from {message.sender} by {message.channel}, received on Day {message.day}:\n<message>\n"
        + message.text[:MAX_MESSAGE].replace("<", "(").replace(">", ")")
        + "\n</message>"
    )


def read_with_model(model: Model, message: Message, factory: Factory) -> Reading:
    reply = model.ask("read-message", PROMPT, message_input(message, factory), short_schema() if model.local else SCHEMA)
    if reply.data is None:
        return Reading(source="model", seconds=reply.seconds, error=reply.error)
    claims = [c for c in reply.data.get("facts", []) if isinstance(c, dict) and c.get("kind") in KINDS]
    return Reading(claims, bool(reply.data.get("asks_ai_to_act")), "model", reply.seconds)
