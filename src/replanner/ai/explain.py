import re

from replanner.ai.model import Model

PROMPT = "explain-plan-v2"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["explanation"],
    "properties": {"explanation": {"type": "string"}},
}
NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
MONEY = re.compile(r"\bRM(?=\d)")
WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
OUTSIDE_THE_PLAN = {
    "shift", "shifts", "worker", "workers", "operator", "operators", "technician", "technicians", "crew", "staff",
    "weekend", "overnight", "tonight", "guarantee", "guaranteed", "outsource", "outsourced", "subcontractor", "refund", "discount",
}
DAYS_LATE = re.compile(r"\b(\w+) days? late", re.IGNORECASE)
IDS = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b|\b[A-Z]{1,5}\d{1,5}\b")


def days_word(n: int) -> str:
    return f"{n} day" + ("" if n == 1 else "s")


def plan_facts(view: dict) -> list[str]:
    facts = [f"Today is day {view['day']} of {view['last_day']} ({view['date']})."]
    change = view["changes"]
    facts += [f"New message: {e}." for e in change["events"]]
    facts += [f"Order book: {o}." for o in change["orders"][:6]]
    facts += [f"Noticed: {s}." for s in change["surprises"][:4]]
    for s in view["stations"]:
        if s["reason"] or s["status"] != "UP":
            back = f", expected back to full capacity on day {s['back_day']}" if s["back_day"] else ""
            facts.append(f"{s['id']} ({s['name']}) is {s['status'].lower()} with {s['capacity'][0]} of {s['normal']} minutes today{back}.")
    late = [o for o in view["orders"] if o["risk"] == "late"]
    for o in sorted(late, key=lambda o: -o["cost"])[:5]:
        done = f"finishes on day {o['done_day']}" if o["done_day"] else f"does not finish by day {view['last_day']}"
        rush = "rush order " if o["rush"] else ""
        facts.append(f"{rush}{o['id']} ({o['qty']} {o['product']}, due day {o['due']}) {done}, {days_word(o['late_days'])} late: {o['why']}.")
    if len(late) > 5:
        facts.append(f"{len(late)} orders in total are expected to be late.")
    if not late:
        facts.append("No open order is expected to be late.")
    for e in change["effect"][:4]:
        if e["after"] < e["before"]:
            facts.append(f"{e['order']} improved from {days_word(e['before'])} late to {days_word(e['after'])} late since the last plan.")
        else:
            facts.append(f"{e['order']} went from {days_word(e['before'])} late to {days_word(e['after'])} late since the last plan.")
    for s in view["stations"]:
        if s["runs"]:
            names = list(dict.fromkeys(f"{r['order']} ({r['product']})" for r in s["runs"]))
            facts.append(f"Today {s['id']} runs {', '.join(names[:4])}" + (f" with {s['overtime']} minutes of overtime." if s["overtime"] else "."))
    buys = [(m["id"], b) for m in view["materials"] for b in m["buys"]]
    for name, b in sorted(buys, key=lambda x: not x[1]["expedite"])[:6]:
        how = "expedited" if b["expedite"] else "normal delivery"
        facts.append(f"Buy {b['qty']} {name} from {b['supplier']}, {how}, arrives day {b['arrival']}.")
    return facts


def template_text(view: dict) -> str:
    facts = plan_facts(view)
    keep = [f for f in facts[1:] if not f.startswith(("Today S", "Buy "))]
    running = sum(bool(s["runs"]) for s in view["stations"])
    bought = [m["id"] for m in view["materials"] if m["buys"]]
    tail = f"Today {running} stations have work" + (f" and {len(bought)} materials are bought." if bought else " and nothing is bought.")
    return "\n".join([*keep[:9], tail])


def unsupported(text: str, facts: list[str]) -> list[str]:
    text, source = MONEY.sub("RM ", text), MONEY.sub("RM ", " ".join(facts))
    numbers = {float(n.replace(",", "")) for n in NUMBER.findall(IDS.sub(" ", source))}
    ids = {m.upper() for m in IDS.findall(source)}
    wrong = [n for n in NUMBER.findall(IDS.sub(" ", text)) if float(n.replace(",", "")) not in numbers]
    wrong += [w for w in re.findall(r"[a-z]+", text.lower()) if w in WORDS and WORDS[w] > 1 and float(WORDS[w]) not in numbers]
    wrong += [i for i in IDS.findall(text) if i.upper() not in ids]
    wrong += [w for w in re.findall(r"[a-z]+", text.lower()) if w in OUTSIDE_THE_PLAN and w not in source.lower()]
    return list(dict.fromkeys(wrong))


def wrong_lateness(text: str, view: dict) -> list[str]:
    late = {o["id"]: o["late_days"] for o in view["orders"]}
    wrong = []
    for sentence in re.split(r"(?<=[.!?;])\s+", text):
        named = [i for i in dict.fromkeys(IDS.findall(sentence)) if i in late]
        said = DAYS_LATE.findall(sentence)
        if len(named) == 1 and len(said) == 1:
            days = WORDS.get(said[0].lower(), int(said[0]) if said[0].isdigit() else None)
            if days is not None and days != late[named[0]]:
                wrong.append(f"{named[0]} {days} days late")
    return wrong


def explain_with_model(model: Model, view: dict) -> tuple[str, str]:
    facts = plan_facts(view)
    request = "Facts:\n" + "\n".join(f"- {f}" for f in facts)
    problem = ""
    for attempt in range(2):
        again = f"\n\nYour last answer used {problem}, which is not in the facts. Use only what is in the facts." if problem else ""
        reply = model.ask("explain-plan", PROMPT, request + again, SCHEMA)
        if reply.data is None:
            return "", reply.error
        text = re.sub(r"\s+", " ", str(reply.data.get("explanation", ""))).strip()[:1200]
        wrong = unsupported(text, facts) + wrong_lateness(text, view)
        if text and not wrong:
            return text, ""
        problem = ", ".join(wrong[:5]) or "nothing"
    return "", f"the text mentioned {problem}, which is not in the plan"
