"""Approved reply data and durable bindings to the current editor revisions."""

from sqlalchemy import select, text

from app.models import QuickReply, QuickReplyRevision, Setting

PREFIX = "ai.reply_keys."


def card(title, kind, mode, when, unless, body, *, trigger="вопрос", fact=""):
    return {
        "title": title,
        "kind": kind,
        "trigger": trigger,
        "mode": mode,
        "when": when,
        "unless": unless,
        "body": body,
        "fact": fact,
        "manager_note": "",
        "review": "",
        "active": True,
        "rules": [],
    }


MARKET_REPLIES = {
    "market_dashboard": card(
        title="Dashboard — Korean-market version",
        kind="Совместимость",
        mode="manual",
        when=(
            "клиент спрашивает или заказывает торпедо (панель приборов, dashboard, crash pad)."
        ),
        unless="клиент уже подтвердил, что ему нужно исполнение для корейского рынка.",
        body="""Hello!

Please note that the dashboard (crash pad) we supply is the version made for the Korean domestic market. It may differ from the version for your market. For example, some Korean versions have no opening for the passenger airbag.

Before ordering, please check with your local dealer by VIN that this part number is correct for your vehicle.
""",
    ),
    "market_rhd": card(
        title="RHD vehicle — parts from Korea are for LHD",
        kind="Совместимость",
        mode="manual",
        when=(
            "клиент из страны с левосторонним движением или пишет, что у него правый руль, и "
            "спрашивает деталь, которая зависит от стороны руля."
        ),
        unless="клиент сам написал, что машина с левым рулём.",
        body="""Hello!

Please note that vehicles in South Korea are left-hand drive (LHD), and the parts we supply are made for LHD vehicles.

For a right-hand drive (RHD) vehicle some parts are different and may not fit: headlights, steering rack, dashboard and interior parts, steering column switches, outside mirrors, and some suspension parts.

Before ordering, please check with your local dealer by VIN that the part number is correct for your vehicle.
""",
    ),
    "units": card(
        title="Engines and transmissions — FCL or wholesale only",
        kind="Ассортимент",
        mode="base",
        when=(
            "клиент спрашивает двигатель в сборе, шорт-блок или коробку передач для Hyundai или "
            "Kia, новые или б/у, одну или несколько штук."
        ),
        unless=(
            "клиент пишет о полном контейнере (FCL) или оптовой партии; двигатель или коробка "
            "для SsangYong, Renault или GM; отдельные детали двигателя или коробки."
        ),
        body="""Hello!

Thank you for your inquiry.

Unfortunately, we are not able to supply engines, short blocks or transmissions as single retail orders.

Used engines and transmissions are supplied only by full container load (FCL). New genuine Hyundai and Kia engines, short blocks and transmissions cannot currently be ordered at retail because of the manufacturer's documentation requirements.

If you are interested in a full container or a wholesale order, please let us know the models and quantities you need, and we will prepare an offer.
""",
    ),
}


def _bindings(db):
    result = {}
    for value in db.scalars(
        select(Setting.value).where(Setting.key.startswith(PREFIX, autoescape=True))
    ):
        for key, entry in value["value"].items():
            if key in result:
                raise RuntimeError(f"Duplicate reply binding: {key}")
            result[key] = entry
    return result


def market_cards(db):
    """Read live revisions by immutable reply ID, even after an editor changes the title."""
    keys = {entry["id"]: key for key, entry in _bindings(db).items()}
    if not keys:
        return {}
    revisions = db.scalars(
        select(QuickReplyRevision)
        .join(QuickReply)
        .where(
            QuickReply.id.in_(list(keys)),
            QuickReply.version == QuickReplyRevision.version,
        )
    )
    return {
        keys[r.reply_id]: {**r.snapshot, "version": r.version}
        for r in revisions
        if r.snapshot["active"]
    }


def _lock(db):
    # Same lock and numbering as create() in the reply editor. Protect concurrent revisions too.
    db.execute(text("SELECT pg_advisory_xact_lock(734061)"))
    db.execute(text("LOCK TABLE quick_replies, quick_reply_revisions IN SHARE ROW EXCLUSIVE MODE"))


def _current(db, row):
    revision = db.get(QuickReplyRevision, (row.id, row.version))
    if (
        not revision
        or revision.snapshot["code"] != row.template_code
        or revision.snapshot["title"] != row.title
        or revision.snapshot["body"] != row.body
    ):
        raise RuntimeError(f"Reply revision mismatch: {row.template_code}")
    return revision


def _save(db, row, data):
    row.version += 1
    row.title, row.body = data["title"], data["body"]
    db.add(row)
    db.flush()
    snapshot = {**data, "code": row.template_code}
    db.add(QuickReplyRevision(reply_id=row.id, version=row.version, snapshot=snapshot))
    return {"id": row.id, "code": row.template_code, "version": row.version}


def publish(db, revision, cards, edits=None):
    """Publish one release as part of the caller's migration transaction."""
    _lock(db)
    known = _bindings(db)
    if db.get(Setting, PREFIX + revision) or set(known).intersection(cards):
        raise RuntimeError(f"Reply bindings already published: {revision}")
    rows = list(db.scalars(select(QuickReply)))
    by_code = {row.template_code: row for row in rows if row.template_code}
    number = max((int(code[1:]) for code in by_code), default=59)
    claimed = {entry["id"] for entry in known.values()}
    bindings, updated = {}, []

    for key, data in cards.items():
        matches = [r for r in rows if r.title.strip().casefold() == data["title"].casefold()]
        if matches:
            row = matches[0]
            if len(matches) != 1 or not row.template_code or row.id in claimed:
                raise RuntimeError(f"Ambiguous reply title: {key}")
            _current(db, row)
        else:
            number += 1
            row = QuickReply(template_code=f"T{number:02d}", version=0)
        bindings[key] = _save(db, row, data)
        claimed.add(row.id)

    for code, (field, expected, replacement) in (edits or {}).items():
        row = by_code.get(code)
        if row and row.id not in claimed:
            current = _current(db, row).snapshot
            if current.get(field) == expected:
                updated.append(_save(db, row, {**current, field: replacement}))

    # Version pins are used only for rollback. Never copy editable text into settings.
    db.add(Setting(key=PREFIX + revision, value={"value": bindings, "edits": updated}))
    db.flush()


def unpublish(db, revision):
    _lock(db)
    record = db.get(Setting, PREFIX + revision)
    if not record:
        raise RuntimeError(f"Missing reply bindings: {revision}")
    restore = []
    # Check every pin before removing anything. A later owner edit must never be discarded.
    for entry in [*record.value["value"].values(), *record.value["edits"]]:
        row = db.get(QuickReply, entry["id"])
        if not row or row.template_code != entry["code"] or row.version != entry["version"]:
            raise RuntimeError(f"Reply changed since migration: {entry['code']}")
        current = _current(db, row)
        old = db.get(QuickReplyRevision, (row.id, row.version - 1)) if row.version > 1 else None
        if row.version > 1 and not old:
            raise RuntimeError(f"Missing previous reply: {row.template_code}")
        restore.append((row, current, old))

    for row, current, old in restore:
        db.delete(current)
        db.flush()
        if old is None:
            db.delete(row)
        else:
            row.title, row.body = old.snapshot["title"], old.snapshot["body"]
            row.version = old.version
    db.delete(record)
    db.flush()
