"""Supplier requests. Commit allocations before notifying 1C of complete orders."""

import json
from contextlib import closing
from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.api import nomenclature, onec_orders
from app.api.auth import current_user
from app.api.onec_orders import DB, order_reader
from app.services.onec_suppliers import fetch_suppliers
from app.services.procurement_progress import (
    REORDER,
    allocation_histories,
    allocation_history,
    availability,
    invoice_lines,
    summarize,
)
from app.services.procurement_sync import (
    invoice_lock,
    sync_summary,
    sync_waiting,
    waiting_payload,
)
from app.services.supply_excel import supply_excel

router = APIRouter(prefix="/api/procurement", dependencies=[Depends(order_reader)])
User = Annotated[object, Depends(current_user)]
Qty = Annotated[int, Field(strict=True, ge=0, le=100000000)]
Label = Annotated[str, Field(min_length=1, max_length=120)]


class Form(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, str_max_length=250, extra="forbid")


class Supplier(Form):
    version: int = 0
    name: Label
    kind: str = ""
    city: str = ""
    address: str = ""
    contact: str = ""
    phone: str = ""
    method: str = ""
    pay: str = ""
    brand: str = ""
    payments: int = Field(default=0, ge=0, le=10**12)
    invoices: int = Field(default=0, ge=0, le=10**12)
    refunds: int = Field(default=0, ge=0, le=10**12)
    credits: int = Field(default=0, ge=0, le=10**12)


class Header(Form):
    buyer: Label
    phone: Label
    brand: Label
    vendor: Label


class Selection(Form):
    invoice: UUID
    part: Label
    kind: str
    asked: int = Field(strict=True, ge=1, le=100000000)


class Draft(Form):
    version: int = 0
    supplier_id: int
    owner: Label
    day: date
    due: date
    header: Header
    lines: list[Selection] = Field(min_length=1, max_length=1000)


class Version(Form):
    version: int


class Answer(Version):
    promised: Qty
    refused: Qty
    received: Qty


def rows(db, sql, **params):
    return [dict(row) for row in db.execute(text(sql), params).mappings()]


def one(db, sql, **params):
    result = rows(db, sql, **params)
    if not result:
        raise HTTPException(404, "Запись не найдена. Обновите список.")
    return result[0]


def check_version(item, version, stage=None):
    if item["version"] != version or (stage and item["stage"] != stage):
        raise HTTPException(409, "Документ изменён. Откройте его заново.")


@router.get("/suppliers")
def suppliers(db: DB):
    result = rows(
        db,
        """
        SELECT s.id,s.version,s.name,s.onec_id,s.details,count(DISTINCT r.id) requests,
               coalesce(sum(l.received * l.price),0) received_value,
               count(*) filter (where l.received>0 and l.price is null) unpriced
        FROM supply_supplier s
        LEFT JOIN supply_request r ON r.supplier_id=s.id AND r.stage<>'cancelled'
        LEFT JOIN supply_line l ON l.request_id=r.id
        GROUP BY s.id ORDER BY lower(s.name)
    """,
    )
    defaults = rows(db, "SELECT buyer,phone FROM supply_defaults")
    return {"items": result, "defaults": defaults[0] if defaults else {}}


@router.post("/suppliers/refresh")
def refresh_suppliers(db: DB, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        current = fetch_suppliers(db)
    except HTTPException as error:
        # Keep local records and existing requests usable during an outage.
        return {**suppliers(db), "onec_error": error.detail}

    if current:
        # Only the key and label are needed for historical requests. A stable
        # ordering prevents concurrent refreshes from locking in opposite order.
        db.execute(
            text("""
                WITH incoming AS (
                    SELECT id, name FROM jsonb_to_recordset(CAST(:batch AS jsonb))
                        AS v(id uuid, name text)
                )
                INSERT INTO supply_supplier (onec_id, name, details)
                SELECT i.id, i.name, CAST(:defaults AS jsonb)
                FROM incoming i LEFT JOIN supply_supplier s ON s.onec_id=i.id
                WHERE s.name IS DISTINCT FROM i.name ORDER BY i.id
                ON CONFLICT (onec_id) DO UPDATE SET name=excluded.name,
                    version=supply_supplier.version+1
                WHERE supply_supplier.name IS DISTINCT FROM excluded.name
            """),
            {
                "batch": json.dumps([{"id": str(v.id), "name": v.label} for v in current.values()]),
                "defaults": Supplier(name="_").model_dump_json(exclude={"version", "name"}),
            },
        )
    result = suppliers(db)
    for item in result["items"]:
        entry = current.get(item["onec_id"])
        if entry:
            item["onec"] = entry.model_dump(exclude={"id", "name"})
    db.commit()
    return result


@router.post("/suppliers")
def save_supplier(body: Supplier, db: DB, supplier_id: int | None = None):
    params = dict(name=body.name, details=body.model_dump_json(exclude={"version", "name"}))
    try:
        if supplier_id is None:
            result = one(
                db,
                """INSERT INTO supply_supplier (name,details)
                VALUES (:name,CAST(:details AS jsonb)) RETURNING id""",
                **params,
            )
        else:
            old = one(
                db,
                "SELECT version,onec_id,name FROM supply_supplier WHERE id=:id FOR UPDATE",
                id=supplier_id,
            )
            check_version(old, body.version)
            if old["onec_id"]:
                if body.name != old["name"][:120].strip() or body.phone or body.address or body.contact:
                    raise HTTPException(409, "Название и контакты поставщика изменяются в 1С.")
            result = one(
                db,
                """UPDATE supply_supplier SET name=:name, details=CAST(:details AS jsonb),
                version=version+1 WHERE id=:id RETURNING id""",
                id=supplier_id,
                **params,
            )
        db.commit()
        return result
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Поставщик с таким названием уже есть.") from None


def read_order(db, invoice):
    try:
        order = onec_orders.Detail.model_validate(onec_orders.fetch(db, {"id": str(invoice)}))
    except ValidationError:
        raise HTTPException(502, "Не удалось прочитать состав заказа из 1С.") from None
    if order.id != invoice:
        raise HTTPException(502, "1С вернула другую накладную.")
    return order


def supplier_types(db, supplier_id):
    supplier = one(db, "SELECT onec_id FROM supply_supplier WHERE id=:id", id=supplier_id)
    if not supplier["onec_id"]:
        raise HTTPException(409, "Для подбора выберите поставщика из 1С.")
    entry = fetch_suppliers(db).get(supplier["onec_id"])
    if not entry:
        raise HTTPException(409, "Поставщик недоступен в 1С. Обновите список поставщиков.")
    if entry.product_types is None:
        raise HTTPException(409, "Для подбора по типам товаров обновите расширение «Коравто» в 1С.")
    codes = {t.code for t in entry.product_types if t.code}
    if not codes:
        raise HTTPException(409, "Заполните «Типы товаров поставщика» в карточке контрагента в 1С.")
    return codes


def catalog(lines):
    with closing(nomenclature.connection()) as conn:
        for line in lines:
            item = conn.execute(
                """SELECT english_name,price_krw FROM articles
                WHERE part_number=? AND nomenclature_type=?""",
                (line["part"], line["kind"]),
            ).fetchone()
            if item:
                line["name"] = (item[0] or "").strip() or line["name"]
                line["price"] = int(item[1]) if item[1] else None


def _reorder_candidates(db, q):
    # Start with actual refusals. Read the current 1C invoice before treating any
    # historic refusal as actionable, including after reallocation or receipt.
    ids = db.scalars(text("""
        SELECT l.invoice FROM supply_line l
        JOIN supply_request r ON r.id=l.request_id
        WHERE r.stage='sent' AND l.refused > 0
        GROUP BY l.invoice ORDER BY max(r.id) DESC, l.invoice
    """)).all()
    candidates = []
    needle = q.strip().casefold()
    for invoice in ids:
        try:
            order = read_order(db, invoice)
        except HTTPException as exc:
            if exc.status_code == 404:
                continue  # Deleted in 1C.
            raise
        if order.closed or order.receipt_status != "ok":
            continue
        if needle and not any(
            needle in field.casefold()
            for field in (order.number, order.channel, order.client, order.client_code, order.tracking)
        ):
            continue
        candidates.append(order)
    histories = allocation_histories(db, [order.id for order in candidates])
    result = []
    for order in candidates:
        lines = invoice_lines(order)
        history = histories[order.id]
        progress = summarize(lines, history)
        if not progress or progress.status != REORDER or any(v["blocked"] for v in lines.values()):
            continue
        # The picker only needs the same public header as the 1C register.
        summary = onec_orders.Summary.model_validate(order.model_dump())
        summary.procurement = progress
        result.append(summary)
    return result


@router.get("/orders")
def selection_orders(
    db: DB,
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 6,
    q: Annotated[str, Query(max_length=100)] = "",
    reorder_only: bool = False,
) -> onec_orders.Page:
    """Prepend actionable refusals and paginate the union without duplicating accepted orders."""
    retry = _reorder_candidates(db, q)
    start = (page - 1) * page_size
    stop = start + page_size
    picked = retry[start:stop]
    total = len(retry)
    if not reorder_only:
        # Only accepted reorders can also occur in the regular 1C stream.
        promoted = {row.id for row in retry if row.status == "Заказ принят"}
        skip = max(0, start - len(retry))
        # One normal request in the common case. When the prefix shifts page
        # boundaries, fetch only as far as the last needed accepted row.
        size = 100 if retry else page_size
        current = 1 if promoted else skip // size + 1
        skip -= (current - 1) * size
        seen = set(promoted)
        while True:
            batch = onec_orders.orders(
                db, page=current, page_size=size, q=q, status="Заказ принят", procurement=True
            )
            total = len(retry) + batch.total - len(promoted)
            for row in batch.orders:
                if len(picked) >= page_size:
                    break
                if row.id in seen:
                    continue
                seen.add(row.id)
                if skip:
                    skip -= 1
                else:
                    picked.append(row)
            if len(picked) >= page_size or current * size >= batch.total or not batch.orders:
                break
            current += 1
    return onec_orders.Page(page=page, page_size=page_size, total=total, orders=picked)


@router.get("/orders/{invoice}")
def pick_order(invoice: UUID, db: DB, supplier_id: int, exclude: int = 0):
    codes = supplier_types(db, supplier_id)
    order = read_order(db, invoice)
    all_items = invoice_lines(order)
    items = {key: line for key, line in all_items.items() if line["type_code"] in codes}
    catalog(items.values())
    history = allocation_history(db, invoice, 0)
    progress = summarize(all_items, history)
    if exclude:
        # Editing releases only this draft for selection, not for the saved status.
        for key in history:
            history[key] = [row for row in history[key] if row["id"] != exclude]
    return dict(
        id=invoice,
        number=order.number,
        client=order.client,
        status=order.status,
        procurement=progress,
        excluded_count=len(all_items) - len(items),
        lines=[availability(line, history.get(key, [])) for key, line in items.items()],
    )


def snapshots(db, selections, supplier_id, orders=None):
    # Both external reads release the DB connection. Check the latest supplier
    # settings after reading invoices and before taking any write locks.
    ids = sorted({line.invoice for line in selections})
    if len(ids) > 50:
        raise HTTPException(422, "В одну заявку можно включить до 50 заказов.")
    if orders is None:
        orders = {}
    orders.update({key: read_order(db, key) for key in ids})
    result = {key: invoice_lines(orders[key]) for key in ids}
    codes = supplier_types(db, supplier_id)
    for selection in selections:
        item = result[selection.invoice].get((selection.part, selection.kind))
        if not item or item["type_code"] not in codes:
            raise HTTPException(
                409, f"{selection.part} · {selection.kind} недоступен для этого поставщика. Обновите подбор."
            )
    catalog(result[s.invoice][s.part, s.kind] for s in selections)
    return result


def validate(db, source, selections, supplier, exclude):
    history = {}
    for invoice in sorted(source):
        invoice_lock(db, invoice)
        history[invoice] = allocation_history(db, invoice, exclude)
    seen = set()
    for selection in selections:
        invoice, key = selection.invoice, (selection.part, selection.kind)
        item = source[invoice].get(key)
        if not item or (invoice, key) in seen:
            raise HTTPException(409, f"{selection.part} · строка изменилась или повторяется.")
        seen.add((invoice, key))
        state = availability(item, history[invoice][key])
        reason = state["blocked"]
        if supplier in state["declined"]:
            reason = "Этот поставщик уже отказал"
        if reason or selection.asked > state["free"]:
            reason = reason or f"Доступно {state['free']} шт."
            raise HTTPException(409, f"{item['number']} / {item['part']} · {reason}.")


def document(db, key, lock=False):
    # Header and lines must belong to the same revision, including during export.
    return one(
        db, "SELECT * FROM supply_request WHERE id=:id" + (" FOR UPDATE" if lock else " FOR SHARE"), id=key
    )


def lines_for(db, key):
    return rows(db, "SELECT * FROM supply_line WHERE request_id=:id ORDER BY id", id=key)


def finish(db, key, actor, action, data):
    db.execute(
        text("""INSERT INTO supply_event(request_id,actor,action,data)
        VALUES (:key,:actor,:action,CAST(:data AS jsonb))"""),
        dict(key=key, actor=str(actor.id), action=action, data=json.dumps(data, default=str)),
    )
    db.commit()
    return {"id": key}


@router.get("/requests")
def requests(db: DB, supplier_id: int = 0, q: str = "", page: int = 1, stage: str = ""):
    return rows(
        db,
        """
        WITH docs AS (
            SELECT r.*,s.name AS supplier,sum(l.asked) AS asked,sum(l.promised) AS promised,
                sum(l.refused) AS refused,sum(l.received) AS received,count(DISTINCT l.invoice) AS orders,
                sum(l.asked*l.price) AS amount,count(*) filter (where l.price is null) AS unpriced
            FROM supply_request r JOIN supply_supplier s ON s.id=r.supplier_id
            JOIN supply_line l ON l.request_id=r.id
            WHERE (:stage='' OR r.stage=:stage) AND (:sid=0 OR r.supplier_id=:sid)
              AND (:q='' OR strpos(lower(concat_ws(' ',r.id,s.name,r.owner)),lower(:q))>0
                OR EXISTS (SELECT 1 FROM supply_line t WHERE t.request_id=r.id AND
                    strpos(lower(concat_ws(' ',t.number,t.part,t.name)),lower(:q))>0))
            GROUP BY r.id,s.name
        ) SELECT *,count(*) OVER() AS total FROM docs ORDER BY id DESC LIMIT 50 OFFSET :start
    """,
        stage=stage,
        sid=supplier_id,
        q=q.strip()[:120],
        start=max(0, page - 1) * 50,
    )


@router.get("/requests/{key}")
def request_info(key: int, db: DB):
    result = document(db, key)
    result["lines"] = lines_for(db, key)
    if result["stage"] == "sent":
        result["status_updates"] = sync_summary(db, key)
    return result


@router.post("/requests")
def draft(body: Draft, db: DB, actor: User, key: int | None = None):
    source = snapshots(db, body.lines, body.supplier_id)
    if key is not None:
        check_version(document(db, key, True), body.version, "draft")
    validate(db, source, body.lines, body.supplier_id, key or 0)
    params = dict(
        sid=body.supplier_id,
        owner=body.owner,
        day=body.day,
        due=body.due,
        header=body.header.model_dump_json(),
    )
    if key is None:
        key = one(
            db,
            """INSERT INTO supply_request (supplier_id,owner,day,due,header,stage,author)
            VALUES (:sid,:owner,:day,:due,CAST(:header AS jsonb),'draft',:actor) RETURNING id""",
            **params,
            actor=str(actor.id),
        )["id"]
    else:
        db.execute(
            text("""UPDATE supply_request SET version=version+1,supplier_id=:sid,owner=:owner,
            day=:day,due=:due,header=CAST(:header AS jsonb) WHERE id=:key"""),
            dict(params, key=key),
        )
        db.execute(text("DELETE FROM supply_line WHERE request_id=:key"), {"key": key})
    db.execute(
        text("""INSERT INTO supply_line (request_id,invoice,number,part,kind,name,price,asked)
        VALUES (:key,:invoice,:number,:part,:kind,:name,:price,:asked)"""),
        [dict(source[s.invoice][s.part, s.kind], key=key, asked=s.asked) for s in body.lines],
    )
    return finish(
        db, key, actor, "draft", dict(supplier=body.supplier_id, lines=body.model_dump()["lines"])
    )


@router.post("/requests/{key}/sent")
def mark_sent(key: int, body: Version, db: DB, actor: User, tasks: BackgroundTasks):
    original = document(db, key)
    check_version(original, body.version, "draft")
    lines = [Selection(**{k: row[k] for k in Selection.model_fields}) for row in lines_for(db, key)]
    orders = {}
    source = snapshots(db, lines, original["supplier_id"], orders)
    doc = document(db, key, True)
    check_version(doc, body.version, "draft")
    validate(db, source, lines, doc["supplier_id"], key)
    db.execute(
        text("""UPDATE supply_request SET stage='sent',sent_at=now(),version=version+1
        WHERE id=:key"""),
        dict(key=key),
    )
    waiting = []
    for order in orders.values():
        payload = waiting_payload(order, allocation_history(db, order.id))
        if payload:
            waiting.append(payload)
    result = finish(db, key, actor, "sent", {"waiting": waiting})
    if waiting:
        tasks.add_task(sync_waiting, key, str(actor.id))
    return result


@router.post("/requests/{key}/sync")
def retry_sync(key: int, body: Version, db: DB, actor: User, tasks: BackgroundTasks):
    check_version(document(db, key), body.version, "sent")
    if not any(r["state"] in ("failed", "pending") for r in sync_summary(db, key)):
        raise HTTPException(409, "Нет статусов для повторной синхронизации.")
    # Keep a visible pending state while the new attempt is running.
    db.execute(text("""
        INSERT INTO supply_event(request_id,actor,action,data)
        SELECT :key,:actor,'waiting',jsonb_build_object('id', last.invoice, 'state', 'pending')
        FROM (
            SELECT DISTINCT ON (data->>'id') data->>'id' AS invoice, data->>'state' AS state
            FROM supply_event WHERE request_id=:key AND action='waiting'
            ORDER BY data->>'id', id DESC
        ) last WHERE last.state='failed'
    """), dict(key=key, actor=str(actor.id)))
    db.commit()
    tasks.add_task(sync_waiting, key, str(actor.id))
    return {"id": key}


@router.post("/requests/{key}/cancel")
def cancel(key: int, body: Version, db: DB, actor: User):
    check_version(document(db, key, True), body.version, "draft")
    db.execute(
        text("UPDATE supply_request SET stage='cancelled',version=version+1 WHERE id=:key"),
        dict(key=key),
    )
    return finish(db, key, actor, "cancel", {})


@router.post("/requests/{key}/lines/{line_id}")
def answer(key: int, line_id: int, body: Answer, db: DB, actor: User):
    check_version(document(db, key, True), body.version, "sent")
    line = one(
        db, "SELECT * FROM supply_line WHERE id=:id AND request_id=:key", id=line_id, key=key
    )
    invoice_lock(db, line["invoice"])
    if (
        body.promised + body.refused > line["asked"]
        or body.received > body.promised
        or body.received < line["received"]
        or body.refused < line["refused"]
    ):
        raise HTTPException(
            422, "Проверьте количество. Проведённую приёмку и отказ уменьшать нельзя."
        )
    db.execute(
        text("""UPDATE supply_line SET promised=:promised,refused=:refused,received=:received
        WHERE id=:id"""),
        dict(id=line_id, **body.model_dump()),
    )
    db.execute(text("UPDATE supply_request SET version=version+1 WHERE id=:key"), dict(key=key))
    return finish(db, key, actor, "answer", dict(line_id=line_id, **body.model_dump()))


@router.get("/requests/{key}/excel")
def excel(key: int, db: DB):
    doc = document(db, key)
    if doc["stage"] == "cancelled":
        raise HTTPException(409, "Заявка отменена.")
    lines = lines_for(db, key)
    if doc["stage"] == "draft":
        selections = [Selection(**{k: row[k] for k in Selection.model_fields}) for row in lines]
        snapshots(db, selections, doc["supplier_id"])
        check_version(document(db, key), doc["version"], "draft")
    data = supply_excel(doc["header"], doc["day"], lines)
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="ORDER-{key}.xlsx"'},
    )
