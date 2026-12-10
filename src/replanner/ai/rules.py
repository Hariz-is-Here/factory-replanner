import re

from replanner.ai.reader import Message, Reading
from replanner.core.factory import Factory

DAY = r"day\s*(\d+)"
ESTIMATE = re.compile(r"\b(about|around|roughly|maybe|thinks?|waiting|estimate|lebih kurang|mungkin|dalam|should be)\b", re.I)
WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5}
DOWN = re.compile(r"\b(down|fault|stopped|broke|broken|failed|rosak|breakdown|alarm|offline|berhenti|dead)\b", re.I)
HALF = re.compile(r"\b(half|separuh|50\s?%)", re.I)
PAST = re.compile(r"\b(yesterday|semalam|last night)\b", re.I)
FIXED = re.compile(r"\b(already fixed|fixed this morning|running normally|dah ok|sudah ok|back to normal since)\b", re.I)
HOLD = re.compile(r"\b(quarantin\w*|failed inspection|failed incoming|blocked|reject\w*|qa hold|on hold)\b", re.I)
YIELD = re.compile(r"\b(yield|scrap)\b", re.I)
LATE = re.compile(r"\b(delay\w*|late|pushed|slip\w*|move back|postpone\w*|hold|lewat|lambat)\b|\+\s?\d+\s*days?", re.I)


def numbers_as_digits(text: str) -> str:
    return re.sub(r"\b(" + "|".join(WORD_NUMBERS) + r")\b", lambda m: str(WORD_NUMBERS[m.group(1).lower()]), text, flags=re.I)


def mentioned(text: str, ids) -> list[str]:
    found = []
    for name in sorted(ids, key=len, reverse=True):
        for m in re.finditer(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.I):
            if not any(start <= m.start() < end for start, end, _ in found):
                found.append((m.start(), m.end(), name))
    return [name for _, _, name in sorted(found)]


def station_in(text: str, factory: Factory) -> str | None:
    ids = mentioned(text, factory.stations)
    if ids:
        return ids[0]
    for station in factory.stations.values():
        for part in re.split(r"[()/]| and ", station.name):
            if len(part.strip()) > 3 and part.strip().lower() in text.lower():
                return station.id
    if re.search(r"\bFCT|ICT\b", text):
        return next((s.id for s in factory.stations.values() if "FCT" in s.name), None)
    return None


def supplier_in(text: str, factory: Factory) -> str | None:
    for sid, name in factory.suppliers.items():
        first_words = " ".join(name.split()[:2]).lower()
        if sid.lower() in text.lower() or first_words in text.lower():
            return sid
    return None


def claim(kind: str, text: str, **fields) -> dict:
    return {"kind": kind, "sure": "estimate" if ESTIMATE.search(text) else "firm", "quote": text[:160], **fields}


def how_long(text: str) -> float | None:
    for pattern in (
        r"(?:in|for|about|roughly|after|maybe|dalam|within|takes|downtime|next)\s+(\d+(?:\.\d+)?)\s*(?:working\s+)?(?:day|hari)",
        r"(\d+(?:\.\d+)?)\s*(?:working\s+)?(?:day|hari)",
    ):
        m = re.search(pattern, text, re.I)
        if m:
            return float(m.group(1))
    if re.search(r"\b(back|ready|siap|ok)\s+(tomorrow|esok)\b", text, re.I):
        return 1.0
    return None


def read_with_rules(message: Message, factory: Factory) -> Reading:
    text = numbers_as_digits(message.text)
    plain = re.sub(r"(\d+)\(s\)|\(s\)", lambda m: m.group(1) or "s", text)
    station, supplier = station_in(plain, factory), supplier_in(plain, factory)
    products = mentioned(plain, factory.products)
    materials = mentioned(plain, factory.materials)
    days = [int(d) for d in re.findall(DAY, plain, re.I)]
    claims = []
    order = re.search(r"\border\s+([A-Z]+\d+)|\b([OT]\d{4})\b", plain)
    if order:
        qty = re.search(r"to\s+(\d+)\s*pcs", plain) or re.search(r"(\d+)\s*(?:pcs|[A-Z]{2}\d{3})", plain)
        claims.append(
            claim("order_change", plain, order_id=order.group(1) or order.group(2), product=products[0] if products else None, qty=float(qty.group(1)) if qty else None, to_day=days[0] if days else None)
        )
    elif products and materials and re.search(r"\b(ecn|engineering change|replace|per unit|switch|changes?|instead of|build)\b", plain, re.I):
        qty = re.search(r"(\d+)\s*x\s", plain) or re.search(r"(\d+)\s+per unit", plain)
        instead = re.search(r"instead of", plain, re.I)
        old, new = materials[0], materials[min(1, len(materials) - 1)]
        if instead and len(materials) > 1:
            old, new = new, old
        if len(materials) == 1 and not qty:
            old = None
        day = days[0] if days else None
        claims.append(claim("bom_change", plain, product=products[0], old_material=old, new_material=new, qty=float(qty.group(1)) if qty else 1.0, from_day=day))
    elif supplier and LATE.search(plain):
        window = re.search(r"day\s*(\d+)[^.]*?(?:to|-|until)\s*(?:day\s*)?(\d+)", plain, re.I)
        late = re.search(r"(\d+)\s*working days|\+\s?(\d+)\s*days?|(?:by|pushed|about)\s+(?:about\s+)?(\d+)\s*days?|(\d+)\s*days?\s+late", plain, re.I)
        first = int(window.group(1)) if window else (days[0] if days else None)
        last = int(window.group(2)) if window else None
        amount = next((float(g) for g in late.groups() if g), None) if late else None
        claims.append(claim("supplier_delay", plain, supplier=supplier, from_day=first, to_day=last, days=amount))
    elif materials and HOLD.search(plain):
        qty = re.search(r"(\d+)\s*(?:pcs|units|pieces)", plain)
        claims.append(claim("quality_hold", plain, material=materials[0], qty=float(qty.group(1)) if qty else None, from_day=message.day))
    elif YIELD.search(plain) and re.search(r"(\d+(?:\.\d+)?)\s*%", plain):
        percent = float(re.search(r"(\d+(?:\.\d+)?)\s*%", plain).group(1))
        scrap = 100 - percent if percent > 50 else percent
        window = re.search(r"day\s*(\d+)\s*(?:to|-|until)\s*(?:day\s*)?(\d+)", plain, re.I)
        first = int(window.group(1)) if window else message.day
        last = int(window.group(2)) if window else (days[-1] if days else None)
        if station is None and re.search(r"\breflow|aoi\b", plain, re.I):
            station = next((s.id for s in factory.stations.values() if "AOI" in s.name), None)
        claims.append(claim("yield_drop", plain, station=station, product=products[0] if products else None, scrap_percent=scrap, from_day=first, to_day=last))
    elif station and (DOWN.search(plain) or HALF.search(plain) or re.search(r"\b(weak|slow)\b", plain, re.I)):
        if PAST.search(plain) and FIXED.search(plain):
            claims.append(claim("past_breakdown", plain, station=station, from_day=message.day - 1))
        else:
            claims.append(claim("breakdown", plain, station=station, from_day=message.day, days=how_long(plain), loss_percent=50.0 if HALF.search(plain) else 100.0))
    return Reading(claims, source="rules")
