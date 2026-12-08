from fastapi import HTTPException
from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert

from app.shop.models import Stock


def baseline(kind, quantity):
    if kind == "RENAULT":
        return {
            "mode": "quantity",
            "quantity": int(quantity or 0),
            "available": bool(quantity and quantity > 0),
        }
    return {"mode": "status", "quantity": 0, "available": kind == "MOBS"}


def states(db, keys):
    rows = db.scalars(select(Stock).where(tuple_(Stock.number, Stock.kind).in_(keys)))
    return {(r.number, r.kind): r for r in rows}


def stock_values(row, saved):
    if not saved:
        return baseline(row["nomenclature_type"], row.get("stock_qty"))
    return {
        "mode": saved.mode,
        "quantity": saved.quantity,
        "available": saved.quantity > 0 if saved.mode == "quantity" else saved.available,
    }


def lock_stock(db, item):
    number, kind = item["number"], item["kind"]
    db.execute(
        insert(Stock)
        .values(number=number, kind=kind, version=1, **baseline(kind, item.get("stock_qty")))
        .on_conflict_do_nothing()
    )
    return db.scalar(
        select(Stock)
        .where(Stock.number == number, Stock.kind == kind)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def require_available(item, qty):
    if not item["available"] or (item["mode"] == "quantity" and item["quantity"] < qty):
        raise HTTPException(409, f"Insufficient stock for {item['number']}")
