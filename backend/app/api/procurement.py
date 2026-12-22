"""Supplier requests. Commit allocations before notifying 1C of complete orders."""

import json
import sqlite3
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from itertools import batched
from typing import Annotated, Literal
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
    BLOCKED_STATUSES,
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
MOBS_BRANDS = ("Hyundai", "Kia")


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
    mobs_brands: list[Literal["Hyundai", "Kia"]] | None = Field(default=None, max_length=2)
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


class DeleteRequest(Version):
    confirmed: Literal[True]


class Answer(Version):
    promised: Qty
    refused: Qty
    received: Qty


class PromiseLine(Form):
    id: int = Field(strict=True, gt=0)
    promised: Qty
    refused: Qty


class Promises(Version):
    lines: list[PromiseLine] = Field(min_length=1, max_length=1000)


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


def request_deletion_enabled(db, *, lock=False):
    # Temporary test switch. Absence of the setting disables the UI and the endpoint.
    query = "SELECT value FROM settings WHERE key='procurement_test_delete'"
    flag = db.scalar(text(query + (" FOR SHARE" if lock else "")))
    return isinstance(flag, dict) and flag.get("enabled") is True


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
    return {
        "items": result,
        "defaults": defaults[0] if defaults else {},
        "allow_request_deletion": request_deletion_enabled(db),
    }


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
                "defaults": Supplier(name="_").model_dump_json(exclude={"version", "name"}, exclude_none=True),
            },
        )
    result = suppliers(db)
    for item in result["items"]:
        entry = current.get(item["onec_id"])
        if entry:
            item["onec"] = entry.model_dump(exclude={"id", "name"})
    db.commit()
    return result


def mobs_codes(types):
    return {t.code for t in types if t.code and (t.name.upper() == "MOBS" or t.code.upper() == "MOBS")}


@router.post("/suppliers")
def save_supplier(body: Supplier, db: DB, supplier_id: int | None = None):
    details = body.model_dump(exclude={"version", "name"}, exclude_none=True)
    if body.mobs_brands is not None:
        if supplier_id is None:
            raise HTTPException(422, "Марки MOBS можно указать только для поставщика из 1С.")
        # Reading the directory releases the DB connection. Do it before locking the row.
        directory = fetch_suppliers(db)
        details["mobs_brands"] = [brand for brand in MOBS_BRANDS if brand in body.mobs_brands]
    try:
        if supplier_id is None:
            result = one(
                db,
                """INSERT INTO supply_supplier (name,details)
                VALUES (:name,CAST(:details AS jsonb)) RETURNING id""",
                name=body.name, details=json.dumps(details),
            )
        else:
            old = one(
                db,
                "SELECT version,onec_id,name,details FROM supply_supplier WHERE id=:id FOR UPDATE",
                id=supplier_id,
            )
            check_version(old, body.version)
            if body.mobs_brands is not None:
                entry = directory.get(old["onec_id"])
                if not entry or not mobs_codes(entry.product_types or []):
                    raise HTTPException(409, "У поставщика нет типа MOBS. Обновите список поставщиков.")
            elif "mobs_brands" in old["details"]:
                # Legacy clients and forms opened while 1C is offline omit the checkboxes.
                details["mobs_brands"] = old["details"]["mobs_brands"]
            if old["onec_id"]:
                if body.name != old["name"][:120].strip() or body.phone or body.address or body.contact:
                    raise HTTPException(409, "Название и контакты поставщика изменяются в 1С.")
            result = one(
                db,
                """UPDATE supply_supplier SET name=:name, details=CAST(:details AS jsonb),
                version=version+1 WHERE id=:id RETURNING id""",
                id=supplier_id,
                name=body.name, details=json.dumps(details),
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


@dataclass(frozen=True)
class SupplierTypes:
    codes: set[str]
    mobs: frozenset[str] = frozenset()
    brands: tuple[str, ...] = MOBS_BRANDS

    def is_mobs(self, line):
        return line["type_code"] in self.mobs or line["kind"] == "MOBS"

    def allows(self, line, matches):
        return line["type_code"] in self.codes and (
            not self.is_mobs(line) or line["part"] in matches
        )

    def matching_parts(self, lines):
        return set(self.matching_brands(lines))

    def matching_brands(self, lines) -> dict[str, list[str]]:
        """Filter by the supplier but keep every compatible MOBS brand for display."""
        if not self.brands:
            return {}
        parts = {
            line["part"] for line in lines
            if line["type_code"] in self.codes and self.is_mobs(line)
        }
        if not parts:
            return {}
        found = defaultdict(set)
        names = {brand.upper(): brand for brand in MOBS_BRANDS}
        try:
            with closing(nomenclature.connection()) as conn:
                for batch in batched(parts, 500):
                    rows = conn.execute(
                        f"""SELECT DISTINCT am.part_number, upper(trim(m.brand))
                        FROM article_models am JOIN models m ON m.id=am.model_id
                        WHERE am.nomenclature_type='MOBS'
                          AND am.part_number IN ({','.join('?' for _ in batch)})
                          AND upper(trim(m.brand)) IN ({','.join('?' for _ in names)})""",
                        (*batch, *names),
                    )
                    for part, brand in rows:
                        found[part.upper()].add(names[brand])
        except sqlite3.Error:
            raise HTTPException(503, "Не удалось проверить совместимые машины MOBS. Повторите подбор.") from None
        return {
            part: [brand for brand in MOBS_BRANDS if brand in brands]
            for part, brands in found.items() if not brands.isdisjoint(self.brands)
        }


def supplier_types(db, supplier_id, *, lock=False):
    directory = fetch_suppliers(db)
    supplier = one(
        db, "SELECT onec_id,details FROM supply_supplier WHERE id=:id" + (" FOR SHARE" if lock else ""),
        id=supplier_id,
    )
    if not supplier["onec_id"]:
        raise HTTPException(409, "Для подбора выберите поставщика из 1С.")
    entry = directory.get(supplier["onec_id"])
    if not entry:
        raise HTTPException(409, "Поставщик недоступен в 1С. Обновите список поставщиков.")
    if entry.product_types is None:
        raise HTTPException(409, "Для подбора по типам товаров обновите расширение «Коравто» в 1С.")
    codes = {t.code for t in entry.product_types if t.code}
    if not codes:
        raise HTTPException(409, "Заполните «Типы товаров поставщика» в карточке контрагента в 1С.")
    return SupplierTypes(
        codes, frozenset(mobs_codes(entry.product_types)),
        tuple(supplier["details"].get("mobs_brands", MOBS_BRANDS)),
    )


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
    return candidates


# Bound concurrent reads across pickers. Workers get only HTTP settings, never
# the request's SQLAlchemy session. Do not fetch contact lists or dialog links.
_picker_reads = ThreadPoolExecutor(max_workers=3)
PickerStatus = Literal[
    "default", "accepted_reorder", "reorder", "all",
    "Готов к закупке", "Заказ принят", "Ждем товары", "Частично получен",
]


def _selection_batches(db, status, q, date_from=None, date_to=None):
    connection = onec_orders.order_connection(db)
    size = 100

    def read(key):
        value, page = key
        params = dict(page=page, page_size=size, status=value, procurement=1)
        if q.strip():
            params["q"] = q.strip()
        if date_from:
            params["date_from"] = date_from.isoformat()
        if date_to:
            params["date_to"] = date_to.isoformat()
        return onec_orders.parse_page(onec_orders.fetch_connected(connection, params), params)

    primary = {
        "default": "Готов к закупке",
        "accepted_reorder": "Заказ принят",
        "all": "Заказ принят",
    }.get(status, status)
    first = _picker_reads.submit(read, (primary, 1)).result()
    heads = [(primary, first)]
    if status == "all":
        # 1C returns the available statuses before applying the status filter.
        # Include unassigned orders, but skip whole archives of closed orders.
        others = [s for s in first.filters.statuses if s != primary and s not in BLOCKED_STATUSES]
        heads.extend(zip(others, _picker_reads.map(read, [(s, 1) for s in others])))
    more = [(s, n) for s, head in heads for n in range(2, (head.total + size - 1) // size + 1)]
    rows = [row for _, head in heads for row in head.orders]
    for batch in _picker_reads.map(read, more):
        rows.extend(batch.orders)
    if status == "all":
        rows.sort(key=lambda row: row.date, reverse=True)
    return rows


def _supplier_lines(lines, history, types, matches, exclude):
    for key, line in lines.items():
        if not types.allows(line, matches):
            continue
        entries = history.get(key, [])
        if exclude:
            # Release only the draft being edited, never a sent request.
            entries = [r for r in entries if r["stage"] != "draft" or r["id"] != exclude]
        yield availability(line, entries)


@router.get("/orders")
def selection_orders(
    db: DB,
    supplier_id: Annotated[int, Query(gt=0)],
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 16,
    q: Annotated[str, Query(max_length=100)] = "",
    status: PickerStatus = "default",
    exclude: Annotated[int, Query(ge=0)] = 0,
    date_from: date | None = None,
    date_to: date | None = None,
) -> onec_orders.Page:
    """Filter the union for this supplier before counting or slicing the page."""
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "Дата начала позже даты окончания.")
    types = supplier_types(db, supplier_id)
    retry = _reorder_candidates(db, q) if status in {"default", "accepted_reorder", "reorder"} else []
    regular = _selection_batches(db, status, q, date_from, date_to) if status != "reorder" else []
    # Refusals are read by invoice ID outside the paged 1C query. Apply the
    # same inclusive calendar dates to both sources before pagination.
    candidates = [
        row for row in retry + regular
        if (not date_from or row.date.date() >= date_from)
        and (not date_to or row.date.date() <= date_to)
    ]
    histories = allocation_histories(db, [row.id for row in candidates])
    orders = [
        (order, invoice_lines(order)) for order in candidates
        if hasattr(order, "items") or order.supply_items
    ]
    matches = types.matching_parts(line for _, lines in orders for line in lines.values())
    start = (page - 1) * page_size
    picked = []
    eligible = set()
    for order, lines in orders:
        if order.id in eligible:
            continue
        detail = hasattr(order, "items")
        history = histories[order.id]
        if not any(
            row["free"] > 0 and not row["blocked"] and supplier_id not in row["declined"]
            for row in _supplier_lines(lines, history, types, matches, exclude)
        ):
            continue
        progress = summarize(lines, history)
        if detail and (not progress or progress.status != REORDER):
            continue  # Historical refusal already covered or resolved.
        if start <= len(eligible) < start + page_size:
            summary = onec_orders.Summary.model_validate(order.model_dump()) if detail else order
            summary.procurement = progress
            picked.append(summary)
        eligible.add(order.id)
    return onec_orders.Page(page=page, page_size=page_size, total=len(eligible), orders=picked)


@router.get("/orders/{invoice}")
def pick_order(invoice: UUID, db: DB, supplier_id: int, exclude: int = 0):
    types = supplier_types(db, supplier_id)
    order = read_order(db, invoice)
    all_items = invoice_lines(order)
    history = allocation_history(db, invoice, 0)
    matches = types.matching_brands(all_items.values())
    items = list(_supplier_lines(all_items, history, types, matches, exclude))
    for item in items:
        if types.is_mobs(item):
            item["mobs_brands"] = matches[item["part"]]
    catalog(items)
    return dict(
        id=invoice,
        number=order.number,
        client=order.client,
        status=order.status,
        procurement=summarize(all_items, history),
        excluded_count=len(all_items) - len(items),
        lines=items,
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
    types = supplier_types(db, supplier_id, lock=True)
    selected = []
    for selection in selections:
        item = result[selection.invoice].get((selection.part, selection.kind))
        if not item or item["type_code"] not in types.codes:
            raise HTTPException(
                409, f"{selection.part} · {selection.kind} недоступен для этого поставщика. Обновите подбор."
            )
        selected.append(item)
    matches = types.matching_parts(selected)
    for item in selected:
        if not types.allows(item, matches):
            raise HTTPException(
                409, f"{item['part']} · MOBS: нет совпадения с марками поставщика. Обновите подбор."
            )
    catalog(selected)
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
        db,
        """SELECT r.* FROM supply_request r WHERE r.id=:id
           AND NOT EXISTS (SELECT 1 FROM supply_event e WHERE e.request_id=r.id AND e.action='delete')"""
        + (" FOR UPDATE" if lock else " FOR SHARE"),
        id=key,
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
            WHERE NOT EXISTS (SELECT 1 FROM supply_event e WHERE e.request_id=r.id AND e.action='delete')
              AND (:stage='' OR r.stage=:stage) AND (:sid=0 OR r.supplier_id=:sid)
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


@router.post("/requests/{key}/delete")
def delete_request(key: int, body: DeleteRequest, db: DB, actor: User):
    if not request_deletion_enabled(db, lock=True):
        raise HTTPException(403, "Удаление заявок отключено. Обновите страницу.")
    doc = document(db, key, True)
    check_version(doc, body.version)
    # Serialize with allocations, receipts and pending 1C status updates.
    for invoice in sorted({line["invoice"] for line in lines_for(db, key)}):
        invoice_lock(db, invoice)
    # Cancellation releases allocations. The event also hides the document
    # from the directory and direct reads without erasing the audit trail.
    db.execute(
        text("UPDATE supply_request SET stage='cancelled',version=version+1 WHERE id=:key"),
        dict(key=key),
    )
    return finish(db, key, actor, "delete", {"stage": doc["stage"], "version": body.version})


@router.post("/requests/{key}/promises")
def save_promises(key: int, body: Promises, db: DB, actor: User):
    check_version(document(db, key, True), body.version, "sent")
    if len({item.id for item in body.lines}) != len(body.lines):
        raise HTTPException(422, "Строка заявки указана повторно.")
    lines = {row["id"]: row for row in lines_for(db, key)}
    invoices = set()
    # Only explicitly edited lines receive a final answer. Untouched zeros are still pending.
    for item in body.lines:
        line = lines.get(item.id)
        if line is None:
            raise HTTPException(409, "Строка не найдена в заявке. Обновите документ.")
        if (
            item.promised + item.refused != line["asked"]
            or item.promised < line["received"]
            or item.refused < line["refused"]
        ):
            raise HTTPException(
                422,
                f"{line['part']} · заказ {line['number']}. Укажите от {line['received']} "
                f"до {line['asked'] - line['refused']} шт. Остаток должен быть в отказе.",
            )
        invoices.add(line["invoice"])

    for invoice in sorted(invoices):
        invoice_lock(db, invoice)
    db.execute(
        text("""UPDATE supply_line SET promised=:promised,refused=:refused
                WHERE request_id=:key AND id=:id"""),
        [dict(key=key, **item.model_dump()) for item in body.lines],
    )
    db.execute(text("UPDATE supply_request SET version=version+1 WHERE id=:key"), dict(key=key))
    return finish(db, key, actor, "promises", body.model_dump())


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
