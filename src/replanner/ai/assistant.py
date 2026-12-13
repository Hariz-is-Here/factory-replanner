import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from replanner.ai.explain import unsupported
from replanner.ai.model import Model
from replanner.core.facts import Breakdown, Fact, SupplierDelay
from replanner.core.view import buys_text

PROMPT = "answer-planner-v1"
MAX_STEPS = 4


def tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    parameters = {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}


TOOLS = [
    tool("look_up", "Everything about one order, material or station.", {"id": {"type": "string", "description": "for example O0012, IC-WIFI or S3"}}, ["id"]),
    tool("list_orders", "A list of open orders.", {"which": {"type": "string", "enum": ["late", "tight", "rush", "all"]}}, ["which"]),
    tool(
        "what_if",
        "Works out what happens if a station stops from tomorrow, or a supplier's deliveries from today come late.",
        {
            "trouble": {"type": "string", "enum": ["station_stops", "supplier_late"]},
            "name": {"type": "string", "description": "the station id or the supplier name"},
            "days": {"type": "integer", "minimum": 1, "maximum": 15},
        },
        ["trouble", "name", "days"],
    ),
]


@dataclass
class Answer:
    text: str
    looked_at: list[str] = field(default_factory=list)
    found: list[str] = field(default_factory=list)
    checked: bool = False


def order_text(o: dict) -> str:
    finish = f"finishes on day {o['done_day']}" if o["done_day"] else "does not finish before the last day"
    late = f"{o['late_days']} days late because {o['why']}, costing RM {o['cost']:,}" if o["risk"] == "late" else "on the due day, no slack" if o["risk"] == "tight" else "on time"
    return f"{o['id']}: {o['qty']} {o['product']}, due day {o['due']}, penalty RM {o['penalty']:,} a day{', rush order' if o['rush'] else ''}, {finish}, {late}. Today: {o['today'] or 'nothing is run for it'}."


def material_text(m: dict) -> str:
    coming = ", ".join(f"{p['qty']:g} from {p['supplier']} on day {p['expected']}" + (f" instead of day {p['promised']}" if p["late"] else "") for p in m["on_order"]) or "nothing"
    short = f"without buying it runs short from day {m['short_day']} by {m['short_qty']:g}" if m["short_day"] else "there is enough for the open orders"
    return f"{m['id']} ({m['name']}): {m['stock']:g} in stock, open orders need {m['needed']:g}, on the way: {coming}, {short}. Bought today: {buys_text(m)}. Used by {', '.join(m['used_by']) or 'no product'}."


def station_text(s: dict) -> str:
    runs = ", ".join(f"{r['order']} ({r['qty']} {r['product']})" for r in s["runs"]) or "nothing"
    back = f" Back to normal on day {s['back_day']}." if s["back_day"] else ""
    return f"{s['id']} ({s['name']}): {s['status'].lower()}, {s['capacity'][0]} of {s['normal']} minutes today, {s['load'][0]} planned, {s['overtime']} minutes of overtime. Runs today: {runs}. {s['reason']}{back}"


def look_up(view: dict, wanted: str) -> str:
    wanted = wanted.strip().upper()
    for rows, text in ((view["orders"], order_text), (view["materials"], material_text), (view["stations"], station_text)):
        for row in rows:
            if row["id"].upper() == wanted:
                return text(row)
    return f"There is no open order, material or station called {wanted[:30]}."


def list_orders(view: dict, which: str) -> str:
    rows = [o for o in view["orders"] if which == "all" or (o["rush"] if which == "rush" else o["risk"] == which)]
    return f"{len(rows)} orders. " + " ".join(order_text(o) for o in sorted(rows, key=lambda o: -o["cost"])[:10])


def trouble_fact(view: dict, trouble: str, name: str, days: int) -> Fact | None:
    name = name.strip().upper()
    if trouble == "station_stops" and name in {s["id"] for s in view["stations"]}:
        return Breakdown(station=name, from_day=view["day"] + 1, days=days, loss_share=1)
    suppliers = {"PACIFIC-ASIA", "KLTRADE"}
    if trouble == "supplier_late" and name.replace(" ", "-") in suppliers:
        return SupplierDelay(supplier=name.replace(" ", "-"), arrival_from=view["day"], delay_days=days)
    return None


def difference_text(difference: dict) -> str:
    lines = [f"{t['label']}, in total: {t['before']:,} in the plan now, {t['after']:,} with this trouble." for t in difference["totals"]]
    moved = [r for r in difference["orders"] if r["before"] and r["after"]["late_days"] != r["before"]["late_days"]]
    for r in sorted(moved, key=lambda r: r["before"]["late_days"] - r["after"]["late_days"])[:6]:
        lines.append(f"{r['after']['id']} goes from {r['before']['late_days']} to {r['after']['late_days']} days late.")
    return " ".join(lines) if moved else " ".join([*lines, "No order changes its number of late days."])


def use_tool(view: dict, name: str, arguments: dict, what_if: Callable[[Fact], dict]) -> str:
    if name == "look_up":
        return look_up(view, str(arguments.get("id", "")))
    if name == "list_orders":
        which = arguments.get("which")
        return list_orders(view, which if which in ("late", "tight", "rush", "all") else "all")
    if name == "what_if":
        try:
            fact = trouble_fact(view, str(arguments.get("trouble")), str(arguments.get("name", "")), int(arguments.get("days", 1)))
        except (TypeError, ValueError):
            fact = None
        if fact is None:
            return "That station or supplier is not known, or the number of days does not make sense."
        if fact.kind == "breakdown":
            start = f"Tried out: {fact.station} stops from day {fact.from_day} for {fact.days:g} days. "
        else:
            start = f"Tried out: {fact.supplier} deliveries from day {fact.arrival_from} come {fact.delay_days:g} days late. "
        return start + difference_text(what_if(fact))
    return "There is no such tool."


def ask(model: Model, view: dict, question: str, what_if: Callable[[Fact], dict]) -> Answer:
    answer = Answer("")
    today = f"Today is day {view['day']} of {view['last_day']}."
    messages = [{"role": "user", "content": f"{today}\nQuestion: {question}"}]
    for _ in range(MAX_STEPS):
        reply = model.talk("answer-planner", PROMPT, messages, TOOLS)
        if reply.data is None:
            answer.text = f"The AI did not answer ({reply.error})."
            return answer
        calls = reply.data["tool_calls"]
        if not calls:
            answer.text = re.sub(r"\s+", " ", reply.data["content"]).strip()[:1500]
            break
        messages.append({"role": "assistant", "content": reply.data["content"], "tool_calls": calls})
        for call in calls[:3]:
            try:
                arguments = json.loads(call["function"]["arguments"] or "{}")
            except ValueError:
                arguments = {}
            result = use_tool(view, call["function"]["name"], arguments, what_if)
            answer.looked_at.append(f"{call['function']['name'].replace('_', ' ')} {' '.join(str(v) for v in arguments.values())}")
            answer.found.append(result)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
    wrong = unsupported(answer.text, [today, question, *answer.found])
    answer.checked = bool(answer.found) and not wrong
    if wrong or not answer.text:
        reason = f"The AI's answer mentioned {', '.join(wrong[:4])}, which the plan does not say, so it is not shown." if wrong else "The AI found no answer."
        answer.text = " ".join([reason, *(["This is what was looked up:", *answer.found] if answer.found else [])])
    return answer
