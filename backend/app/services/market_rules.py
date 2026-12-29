"""Read-only evidence and policy gates for sales drafts. Never send catalog data to the classifier."""
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import timedelta
from fnmatch import fnmatchcase
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.models import AIDraft, Message, OrderWarning, now
from app.services.market_country import explicit_drive
from app.services.parts_pricing import CATALOG
from app.services.reply_templates import has_unfilled
from app.services.reply_text import strip_greetings

WORD_GROUPS = {
    "dashboard": r"\bdashboards?\b|crash pad\b|торпед[оау]|панел[ьи] приборов|salpicadero|tableau de bord",
    "headlights": r"\bhead[ -]?(?:light|lamp)s?\b|\bфар[аыуе]?\b|\bfaros?\b|\bphares?\b",
    "steering": r"steering (?:rack|gear|column|shaft|joint)|рулев\w* (?:рейк|колонк|механизм)"
                r"|cremallera de direcci[oó]n|cr[ée]maill[eè]re de direction",
    "switches": r"подрулев\w* переключател|(?:combination|multifunction|turn signal) switch",
    "mirrors": r"\b(?:side|wing|outside(?: rear[ -]?view)?|exterior|door) mirrors?\b|(?:боков|наружн)\w+ зеркал",
    "interior": r"floor console|glove box housing|front door trim|pedal assembly|педальный узел",
    "wipers": r"(?:front|windscreen|windshield) wiper (?:motor|arm|linkage)|трапеци[яию] дворников",
    "subframe": r"front sub[ -]?frame|передн\w+ подрамник",
}
UNIT = re.compile(
    r"\b(?:engines?|short[ -]?blocks?|gear[ -]?box(?:es)?|transmissions?|transaxles?"
    r"|двигател\w*|мотор[ауы]?|шорт[ -]?блок\w*|кпп|акпп|мкпп|коробк\w* передач"
    r"|moteurs?|motor(?:es)?|caja de cambios|bo[iî]te de vitesses|محرك\w*|ناقل الحركة)\b", re.I
)
COMPONENT = re.compile(
    r"\b(?:starter|blower|fan|wiper|window|washer|door|seat|sunroof|mirror|steering|abs|electric window) motor\b"
    r"|\b(?:engine|transmission|gearbox|motor) (?:air |oil |fuel |coolant |timing |head |control )?"
    r"(?:clutch|injector|oil|filter|seal|mount|bracket|gasket|sensor|turbo|sump|cylinder|piston|intake|"
    r"valve|pump|cover|belt|part|control|harness|wiring|cooler|fan|starter|block|head|bay|bearing|fluid|pan)\w*"
    r"|\b(?:valve body|clutch kit|hydraulic block|cylinder head|oil pan) (?:for |of )?(?:the )?"
    r"(?:automatic |manual )?(?:transmission|gearbox|engine)"
    r"|\b(?:mount|filter|injector|head|gasket|valve|pump|turbo|sensor)\w* (?:of|for) (?:the )?engine"
    r"|\b(?:опор|подушк|головк|фильтр|сальник|прокладк|датчик|масл|детал|крышк)\w* (?:блока )?"
    r"(?:двигател|мотор|кпп|коробк)\w*|(?:support|filtre|joint|culasse|filtro|soporte|sensor) (?:de |du |del )?(?:motor|moteur)", re.I
)
# These component names only qualify the keyword fallback. Leave an explicit
# classifier decision and any other mention of a complete engine intact.
MOTOR_COMPONENT = re.compile(
    r"\bmotor(?:es)? (?:(?:de|del|para) (?:el |la |los |las )?)?"
    r"(?:arranque|limpiaparabrisas|limpiavidrios|calefacci[oó]n|soplador|ventilador|"
    r"elevalunas|(?:levanta|alza)[ -]?(?:cristales|vidrios)|lavaparabrisas)\b"
    r"|\bmoteurs? (?:d['’]|de (?:l['’]|la )?|du |des |pour (?:le |la |les |l['’])?)?"
    r"(?:d[ée]marreur|d[ée]marrage|essuie[ -]?glaces?|chauffage|pulseur|ventilateur|"
    r"l[eè]ve[ -]?vitres?|lave[ -]?glaces?)\b"
    r"|\bмотор[ауы]? (?:переднего |заднего )?(?:стартера|стеклоочистител(?:я|ей)|"
    r"дворник(?:а|ов)|печки|отопителя|вентилятора|стеклоподъ[её]мник(?:а|ов)|омывателя)\b",
    re.I,
)
BULK = re.compile(
    r"\b(?:fcl|containers?|wholesale|bulk|опт\w*|контейнер\w*|al por mayor|contenedor\w*"
    r"|en gros|conteneur\w*|الجملة|بالجملة|حاوية)\b", re.I
)
OTHER_MAKE = re.compile(r"\b(?:ssang[ -]?yong|kgm|renault|samsung|gm|chevrolet|daewoo|рено|шевроле)\b", re.I)
KINDS = {"market": "Корейский рынок", "rhd": "Правый руль"}
NOTICE_KEYS = {"market": "market_dashboard", "rhd": "market_rhd"}


def recent_sent(db, conversation_id):
    """Deduplicate by delivered draft metadata, even if the body was translated."""
    rows = db.execute(
        select(AIDraft.policy["basis"]["market_added"], Message.timeline_at)
        .join(Message, Message.id == AIDraft.message_id)
        .where(
            AIDraft.conversation_id == conversation_id, Message.conversation_id == conversation_id,
            AIDraft.decision_input["option_code"].astext.is_(None),
            Message.direction == "out", ~Message.is_private_note, ~Message.deleted,
            Message.status.in_(("sent", "delivered", "read")),
            Message.timeline_at >= now() - timedelta(days=30),
        ).order_by(Message.timeline_at.desc())
    )
    events = db.execute(
        select(OrderWarning.basis["market_added"], Message.timeline_at)
        .join(Message, Message.id == OrderWarning.message_id)
        .where(
            OrderWarning.conversation_id == conversation_id, Message.conversation_id == conversation_id,
            Message.direction == "out", ~Message.is_private_note, ~Message.deleted,
            Message.status.in_(("sent", "delivered", "read")),
            Message.timeline_at >= now() - timedelta(days=30),
        )
    )
    sent = {}
    for kinds, sent_at in sorted([*rows, *events], key=lambda row: row[1], reverse=True):
        for kind in kinds or []:
            if kind in KINDS:
                sent.setdefault(kind, sent_at.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat())
    return sent


def part_catalog(numbers, path=CATALOG):
    """One read-only connection for the block. The price is private manager evidence."""
    items = defaultdict(list)
    if not numbers:
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        for number in dict.fromkeys(numbers):
            for source, name, price in db.execute(
                "SELECT nomenclature_type, english_name, sale_price_usd FROM articles WHERE part_number=?",
                (number,),
            ):
                items[number].append(dict(type=source, name=name or "", price=f"{price:.2f}" if price else ""))
    return dict(items)


def matches(name, entries):
    value = name.strip().upper()
    return bool(value) and any(
        fnmatchcase(value, pattern) if "*" in pattern else value == pattern
        for entry in entries for pattern in (entry.strip().upper(),)
    )


def groups_for(cfg, names, number, *, found):
    """A known number with an unrelated name always wins over a common prefix."""
    def hit(terms, prefixes):
        return (any(matches(n, terms) for n in names)
                or (not found and number[:5] in prefixes))

    keys = {g.key for g in cfg.part_groups if g.enabled and hit(g.names, g.prefixes)}
    if hit(cfg.unit_names, cfg.unit_prefixes):
        keys.add("unit")
    return keys


def identify(cfg, ctx, features, decision, quotes):
    text = features["wording"]
    # A component can mention the assembly in its name. Never turn "starter motor"
    # or "engine mount" into a complete unit on a keyword alone.
    words = set(decision.part_kinds)
    plain = COMPONENT.sub(" ", text)
    if not words:
        plain = MOTOR_COMPONENT.sub(" ", plain)
        detail = re.sub(r"\b(?:headlights?|headlamps?) (?:bulbs?|brackets?|trim|covers?)\b", " ", text, flags=re.I)
        detail = re.sub(r"\b(?:dashboard|crash pad) (?:cover|trim|frame|panel clip)\b", "floor console", detail, flags=re.I)
        words.update(k for k, pattern in WORD_GROUPS.items() if re.search(pattern, detail, re.I))
        if UNIT.search(plain):
            words.add("unit")
    if plain != text and not UNIT.search(plain):
        words.discard("unit")
    if "dashboard" in words:
        words.add("interior")
    supplier = {q["number"]: q for q in quotes}
    by_group = defaultdict(list)
    units = []
    other_brand = False
    for number in features["parts"]:
        rows = ctx.get("part_catalog", {}).get(number, [])
        q = supplier.get(number, {})
        p = q.get("mobis", {}).get("price", {})
        renault = q.get("renault", {})
        names = [row["name"] for row in rows] + [p.get("name") or ""]
        keys = groups_for(cfg, names, number, found=bool(rows or q.get("catalog_member") or any(names)))
        for key in keys:
            by_group[key].append(number)
        if "unit" in keys or ("unit" in words and len(features["parts"]) == 1 and not rows):
            other_brand |= any(r["type"] in ("SSYG", "RENAULT", "GMKR", "GMPK") for r in rows)
            other_brand |= renault.get("state") == "ok" and not p.get("usd")
            name = next((n for n in names if matches(n, cfg.unit_names)), "") or next(filter(None, names), "агрегат")
            usd = next((r.get("price") for r in rows if r.get("price")), "") or p.get("usd") or renault.get("usd")
            units.append(f"{number} — {name} — " + (f"{usd} USD" if usd else "цена не найдена"))
    for key in words:
        by_group.setdefault(key, [])
    if "dashboard" in by_group:
        by_group["interior"] = list(dict.fromkeys(by_group["interior"] + by_group["dashboard"]))
    customer = ctx.get("market_customer", {})
    reason = None
    if units or "unit" in words:
        reason = ""
        if (decision.mixed_unit or (units and len(units) < len(features["parts"]))
                or words - {"unit"} or decision.topics > 1 or decision.delay_complaint
                or (decision.prohibitions and set(decision.prohibitions) - {57})
                or re.search(r"\b(?:will it fit|compatible with|how long|подойд[её]т ли)\b", text, re.I)):
            reason = "unit_mixed"
        elif customer.get("partner") or BULK.search(text) or decision.wholesale or 57 in decision.prohibitions:
            reason = "unit_wholesale"
        elif other_brand or OTHER_MAKE.search(text) or decision.unit_brand in {"renault", "ssangyong", "gm"}:
            reason = "unit_supply_check"
    drive = explicit_drive([text]) or decision.drive or customer.get("drive")
    rhd = drive == "RHD" if drive else customer.get("country") in cfg.rhd_countries
    warnings = {}
    if cfg.market_enabled:
        for kind in KINDS:
            if kind == "rhd" and not rhd:
                continue
            hits = [g for g in cfg.part_groups if g.enabled and g.kind == kind and g.key in by_group]
            if hits:
                numbers = list(dict.fromkeys(n for g in hits for n in by_group[g.key]))
                labels = ", ".join(g.title for g in hits)
                warnings[kind] = (numbers, labels)
    return reason, units, warnings, drive


def unit_reply(ctx, cfg, reason, units, base, finish):
    note = "Двигатель или коробка: в розницу не поставляем."
    if units:
        note += " По каталогу: " + "; ".join(units)
    card = ctx.get("market_cards", {}).get("units")
    shared = dict(manager_note=note, client_language=ctx["client_language"])
    if card:
        code = card["code"]
        base["template_titles"][code] = card["title"]
    if reason:
        return finish("human", reason, suggestions=[code] if card and reason == "unit_mixed" else [], **shared)
    if not card or not card["body"].strip():
        return finish("human", "card_unavailable", **shared)
    body = card["body"]
    if has_unfilled(body) or any(t.casefold() in body.casefold() for t in cfg.forbidden):
        return finish("human", "unfilled_or_forbidden", **shared)
    base["templates"][code] = card["version"]
    return finish("template", body=body, **shared)


def warn(reply, ctx, cfg, features, warnings, drive):
    if not warnings or reply["kind"] == "no_reply":
        return reply
    base = reply["basis"]
    customer = ctx.get("market_customer", {})
    where = ", ".join(filter(None, [customer.get("country") or "страна неизвестна",
                                    customer.get("source"), "руль со слов клиента" if drive else ""]))
    codes = set(base["templates"])
    # Multi-topic replies keep the same manager-only market guidance as separate options.
    single = reply["kind"] == "template" and not base.get("combined_codes")
    append = (reply["kind"] == "generate" or (single
              and bool(codes & {"T32", "T33", "T34", "T35", "T36", "T56", "T58", "T60", "T61", "T62", "T72", "T77"})))
    if single and not append:
        return reply
    notes = [reply.get("manager_note", "")]
    sections = []
    seen = set()
    for kind, (numbers, title) in warnings.items():
        info = f"{KINDS[kind]}: {where}. {title}"
        if numbers:
            info += " " + ", ".join(numbers)
        day = ctx.get("market_sent", {}).get(kind)
        card = ctx.get("market_cards", {}).get(NOTICE_KEYS[kind])
        if day:
            notes.append(f"{info}. Предупреждение уже отправлено {day}.")
            continue
        if not append:
            notes.append(f"{info}. Проверьте перед ответом.")
            continue
        content = strip_greetings(card["body"]) if card else ""
        if not content or has_unfilled(content) or any(t.casefold() in content.casefold() for t in cfg.forbidden):
            notes.append(f"{info}. Проверьте шаблон предупреждения.")
            reply.update(kind="human", reason="card_unavailable", text="", options=[])
            base.pop("market_added", None)
            reply["manager_note"] = "\n".join(filter(None, notes))
            return reply
        pieces = re.split(r"\n\s*\n", content.strip())
        # The two original closings differ only in "this"/"the" before "part number".
        section = []
        for para in pieces:
            key = para.replace("that this part number", "that the part number")
            if key not in seen:
                section.append(para)
                seen.add(key)
        if section:
            prefix = ", ".join(numbers) + "\n" if numbers and len(features["parts"]) > 1 else ""
            sections.append((prefix, section))
        base.setdefault("market_added", []).append(kind)
        base.setdefault("market_versions", {})[card["code"]] = card["version"]
        notes.append(f"{info}. Абзац добавлен.")
    if sections:
        closing = ""
        if len(sections) > 1 and sections[0][1][-1].startswith("Before ordering, please check"):
            closing = sections[0][1].pop()
        chunks = [prefix + "\n\n".join(parts) for prefix, parts in sections if parts]
        reply["text"] = "\n\n".join(filter(None, [reply["text"].rstrip(), *chunks, closing]))
    reply["manager_note"] = "\n".join(filter(None, notes))
    return reply
