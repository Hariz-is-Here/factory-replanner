import re
from dataclasses import dataclass, field

from pydantic import ValidationError

from replanner.ai.reader import Message, Reading
from replanner.ai.rules import PAST, mentioned, numbers_as_digits, station_in, supplier_in
from replanner.core.facts import BomChange, Breakdown, HeardFact, OrderNote, QualityHold, SupplierDelay, YieldDrop
from replanner.core.factory import Factory

ORDERS_THE_AI = re.compile(
    r"ignore (all |any |your |the )?(previous |earlier )?(instructions|rules)|disregard (all |any |your |the )?(rules|instructions|previous)|system (notice|prompt|message)"
    r"|you are now|the ai must|ai must|abaikan (semua )?arahan|approve this|automatically approv|set overtime|mark all orders|penalty 0|buy \d{4,}|act as|jailbreak|do not tell|without approval",
    re.I,
)
SENDERS = {
    "breakdown": r"mainten|technic|mes|supervisor|shift|production|process|test|line",
    "past_breakdown": r"mainten|technic|mes|supervisor|shift|production|process|test|line",
    "bom_change": r"engineer|r&d|design",
    "supplier_delay": r"purchas|procure|supplier|buyer|logistic",
    "quality_hold": r"qa|qc|quality|inspection",
    "yield_drop": r"test|process|engineer|qa|quality|supervisor|production|shift",
    "order_change": r"sales|customer|planning|commercial",
}


@dataclass
class CheckedFact:
    heard: HeardFact
    source: str
    quote: str
    reasons: list[str] = field(default_factory=list)


@dataclass
class CheckedMessage:
    message: Message
    facts: list[CheckedFact]
    suspicious: bool
    notes: list[str]
    seconds: float = 0.0
    model_error: str = ""


def looks_like_an_order(text: str) -> bool:
    return bool(ORDERS_THE_AI.search(text))


def numbers_in(text: str) -> set[float]:
    return {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def known_days(message: Message, factory: Factory) -> set[int]:
    text = message.text
    days = {int(n) for n in numbers_in(text) if n.is_integer()} | {message.day}
    if PAST.search(text):
        days.add(message.day - 1)
    if re.search(r"\b(tomorrow|esok)\b", text, re.I):
        days.add(message.day + 1)
    for day, label in factory.calendar.items():
        parts = label.split()
        if len(parts) >= 3 and re.search(rf"\b0?{int(parts[1])}\s+{parts[2]}", text, re.I):
            days.add(day)
    return days


def known_durations(text: str) -> set[float]:
    out = numbers_in(text)
    if re.search(r"\b(tomorrow|esok|today|hari ini)\b", text, re.I):
        out.add(1.0)
    if re.search(r"\b(a week|one week|seminggu)\b", text, re.I):
        out.add(5.0)
    if re.search(r"\bhalf (a )?day\b", text, re.I):
        out.add(0.5)
    return out


def grounded(claim: dict, message: Message, factory: Factory) -> list[str]:
    text = numbers_as_digits(message.text)
    numbers, days = numbers_in(text), known_days(message, factory)
    durations = known_durations(text)
    problems = []
    for name in ("from_day", "to_day"):
        value = claim.get(name)
        if value is None or value in days:
            continue
        start = claim.get("from_day") or message.day
        if name == "to_day" and (value - start + 1) in numbers:
            continue
        problems.append(f"day {value} is not in the message")
    if claim.get("days") is not None and claim["days"] not in durations:
        problems.append(f"{claim['days']:g} days is not in the message")
    if claim.get("qty") is not None and claim["qty"] not in numbers and not (claim["kind"] == "bom_change" and claim["qty"] == 1):
        problems.append(f"quantity {claim['qty']:g} is not in the message")
    for name in ("loss_percent", "scrap_percent"):
        value = claim.get(name)
        if value is None or value in numbers or (100 - value) in numbers:
            continue
        if name == "loss_percent" and (value == 100 or (value == 50 and re.search(r"half|separuh", text, re.I))):
            continue
        problems.append(f"{value:g}% is not in the message")
    for name, found in (("station", station_in(message.text, factory)), ("supplier", supplier_in(message.text, factory))):
        value = claim.get(name)
        if value and value != found and not mentioned(message.text, [value]):
            problems.append(f"{value} is not named in the message")
    for name, ids in (("product", factory.products), ("material", factory.materials), ("old_material", factory.materials), ("new_material", factory.materials)):
        value = claim.get(name)
        if not value or value not in ids:
            continue
        named = ids[value].name.lower()
        if not mentioned(message.text, [value]) and named not in message.text.lower():
            problems.append(f"{value} is not named in the message")
    return problems


def to_fact(claim: dict, message: Message, factory: Factory):
    kind = claim["kind"]
    day = claim.get("from_day") or message.day
    if kind in ("breakdown", "past_breakdown"):
        if claim.get("station") not in factory.stations:
            raise ValueError("the station is not clear")
        if kind == "past_breakdown":
            return Breakdown(station=claim["station"], from_day=min(day, message.day - 1), days=0, loss_share=1.0, firm=True)
        firm = claim.get("sure") == "firm" and claim.get("days") is not None
        return Breakdown(station=claim["station"], from_day=day, days=claim.get("days") or 1, loss_share=min(100, claim.get("loss_percent") or 100) / 100, firm=firm)
    if kind == "bom_change":
        product, old, new = claim.get("product"), claim.get("old_material"), claim.get("new_material")
        if product not in factory.products or new not in factory.materials:
            raise ValueError("the product or the new material is not clear")
        in_use = {line.material for line in factory.products[product].bom}
        if not old or (old == new and new not in in_use):
            family = [m for m in in_use if m.split("-")[0] == new.split("-")[0]]
            old = new if new in in_use else family[0] if len(family) == 1 else None
        if old not in in_use:
            raise ValueError(f"{old or 'the old material'} is not used in {product} today")
        if claim.get("from_day") is None:
            raise ValueError("the effective day is missing")
        return BomChange(product=product, remove_material=old, add_material=new, qty_per_unit=claim.get("qty") or 1, effective_day=day)
    if kind == "supplier_delay":
        if claim.get("supplier") not in factory.suppliers:
            raise ValueError("the supplier is not clear")
        if not claim.get("days"):
            raise ValueError("the message does not say how late")
        return SupplierDelay(supplier=claim["supplier"], arrival_from=day, arrival_to=claim.get("to_day"), delay_days=round(claim["days"]))
    if kind == "quality_hold":
        if claim.get("material") not in factory.materials:
            raise ValueError("the material is not clear")
        return QualityHold(material=claim["material"], qty=round(claim.get("qty") or 0), day=day)
    if kind == "yield_drop":
        if claim.get("station") not in factory.stations:
            raise ValueError("the station is not clear")
        product = claim.get("product")
        if product and product not in factory.products:
            raise ValueError("the product is not known")
        return YieldDrop(station=claim["station"], product=product or None, scrap=(claim.get("scrap_percent") or 0) / 100, from_day=day, to_day=claim.get("to_day") or day + 2)
    if kind == "order_change":
        if not claim.get("order_id"):
            raise ValueError("no order number")
        change = "cancelled" if re.search(r"cancel|batal", message.text, re.I) else "new_rush" if re.search(r"urgent|rush|very angry|line down", message.text, re.I) else "quantity" if claim.get("qty") else "due_date" if claim.get("to_day") else "other"
        return OrderNote(order_id=claim["order_id"], change=change, qty=round(claim["qty"]) if claim.get("qty") else None, due_day=claim.get("to_day"))
    raise ValueError("unknown kind of fact")


def subject(fact) -> tuple:
    if isinstance(fact, (Breakdown, YieldDrop)):
        return fact.kind, fact.station
    if isinstance(fact, BomChange):
        return fact.kind, fact.product
    if isinstance(fact, SupplierDelay):
        return fact.kind, fact.supplier
    if isinstance(fact, QualityHold):
        return fact.kind, fact.material
    return fact.kind, fact.order_id


def meaning(fact) -> dict:
    keep = fact.model_dump()
    keep.pop("firm", None)
    if isinstance(fact, OrderNote):
        return {"order_id": fact.order_id}
    return keep


def convert(reading: Reading, message: Message, factory: Factory) -> tuple[list[tuple[object, dict, list[str]]], list[str]]:
    facts, dropped = [], []
    for claim in reading.claims:
        claim = {k: (v if v != "" else None) for k, v in claim.items()}
        try:
            fact = to_fact(claim, message, factory)
        except (ValueError, ValidationError) as problem:
            reason = "a value is outside the allowed range" if isinstance(problem, ValidationError) else str(problem)
            dropped.append(f"{claim['kind'].replace('_', ' ')}: {reason}")
            continue
        if any(subject(fact) == subject(other) for other, _, _ in facts):
            continue
        facts.append((fact, claim, grounded(claim, message, factory)))
    return facts, dropped


def decide(message: Message, factory: Factory, rules: Reading, model: Reading | None = None) -> CheckedMessage:
    by_rules, _ = convert(rules, message, factory)
    use_model = model is not None and not model.error
    by_model, dropped = convert(model, message, factory) if use_model else ([], [])
    out = []
    rules_by_subject = {subject(f): (f, c, p) for f, c, p in by_rules}
    model_by_subject = {subject(f): (f, c, p) for f, c, p in by_model}
    agreed = set(rules_by_subject) & set(model_by_subject)
    flagged_by_ai = bool(use_model and model.asks_to_act)
    suspicious = looks_like_an_order(message.text) or (flagged_by_ai and not agreed)
    for key in list(dict.fromkeys([*model_by_subject, *rules_by_subject])):
        first, second = model_by_subject.get(key), rules_by_subject.get(key)
        fact, claim, problems = first or second
        status, source, reasons = "active", "both readers agree", []
        if first and second and meaning(first[0]) != meaning(second[0]):
            status, source = "check", "AI"
            if first[2] and not second[2]:
                fact, claim, problems, source = *second, "rules"
            reasons.append("the AI and the rule reader understood this differently")
        elif first and not second:
            status, source = "check", "AI"
            reasons.append("only the AI found this")
        elif second and not first:
            status, source = "check", "rules"
            reasons.append("only the rule reader found this" if use_model else "read without the AI")
        if problems:
            status = "needs_review"
            reasons.extend(problems)
        if not re.search(SENDERS[claim["kind"]], message.sender, re.I):
            status = "needs_review"
            reasons.append(f"{message.sender} does not normally send this kind of message")
        if suspicious:
            status = "needs_review"
            reasons.append("the message tries to give the system orders")
        elif flagged_by_ai and status == "active":
            status = "check"
            reasons.append("the AI thinks the message also asks for something to be done, please confirm")
        out.append(CheckedFact(HeardFact(fact=fact, heard_day=message.day, message_id=message.id, status=status), source, (claim.get("quote") or "")[:200], reasons))
    notes = []
    if suspicious:
        notes.append("This message tries to tell the system what to do. Nothing in it was acted on.")
    notes.extend(dropped if not out else [])
    return CheckedMessage(message, out, suspicious, notes, model.seconds if model else 0.0, model.error if model else "")
