"""Encrypted daily PayPal reports. Dates belong to the Korean business day."""

import asyncio
import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from sqlalchemy import DateTime, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.db import Base, SessionLocal
from app.core.security import decrypt, encrypt, token_hash
from app.core.settings import direct_secret, put_setting
from app.integrations import paypal
from app.models import Setting, now
from app.services.paypal_orders import attach_orders

KST = ZoneInfo("Asia/Seoul")
KEY = "paypal.journal.connection"
SEARCH = (
    "transaction_id",
    "event_code",
    "invoice_id",
    "reference_id",
    "payer_name",
    "payer_email",
    "subject",
    "order_number",
)


class PayPalDay(Base):
    """An empty day is distinct from a missing day. Only complete pages replace prior data."""

    __tablename__ = "paypal_journal_days"

    account: Mapped[str] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payload: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)

    @property
    def context(self) -> str:
        return f"paypal:{self.account}:{self.day}"


@dataclass(frozen=True, repr=False)
class Connection:
    environment: str
    client_id: str
    client_secret: str

    @property
    def account(self) -> str:
        return token_hash(self.environment + ":" + self.client_id)

    def fetch(self, start: datetime, end: datetime) -> paypal.Report:
        # Called from a sync FastAPI endpoint or background thread, never the main loop.
        return asyncio.run(
            paypal.fetch_transactions(
                self.client_id, self.client_secret, self.environment, start, end
            )
        )

    def check(self) -> None:
        end = now().replace(microsecond=0)
        self.fetch(end - timedelta(days=1), end)


def connection(db: Session) -> Connection | None:
    raw = direct_secret(db, KEY)
    return Connection(**json.loads(raw)) if raw else None


class ConnectionChanged(Exception):
    pass


def lock_connection(db: Session, expected: Connection | None) -> None:
    db.scalar(
        select(Setting)
        .where(Setting.key == KEY)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if connection(db) != expected:
        raise ConnectionChanged


def save_connection(
    db: Session, old: Connection | None, new: Connection, actor: str | None
) -> None:
    db.commit()  # No database connection held while the provider responds.
    new.check()
    lock_connection(db, old)
    put_setting(db, KEY, json.dumps(asdict(new)), True, actor)
    db.commit()


def midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, KST).astimezone(UTC)


def period(start: date | None, end: date | None) -> tuple[date, date]:
    today = now().astimezone(KST).date()
    end = end or today
    if end > today or end.year < 2000:
        raise ValueError("Укажите дату окончания до сегодняшнего дня включительно.")
    start = start or end - timedelta(days=29)
    if not 0 <= (end - start).days < 31:
        raise ValueError("Выберите период от 1 до 31 дня.")
    return start, end


def _utc(value: datetime) -> datetime:
    # PostgreSQL keeps offsets, SQLite test fixtures return naive UTC timestamps.
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _unpack(record: PayPalDay) -> paypal.Report:
    if not record.payload:
        return paypal.Report([])
    data = decrypt(record.payload, record.context)
    if isinstance(data, list):  # Initial reports had no provider timestamp.
        return paypal.Report(data)
    stamp = data.get("refreshed_at")
    return paypal.Report(data["rows"], datetime.fromisoformat(stamp) if stamp else None)


def _save_days(
    db: Session,
    cfg: Connection,
    start: date,
    end: date,
    at: datetime,
    report: paypal.Report,
    error: str | None,
) -> int:
    # Serialize overlapping refreshes by locking only for this short write.
    lock_connection(db, cfg)
    grouped: dict[date, list[dict]] = {
        start + timedelta(days=i): [] for i in range((end - start).days + 1)
    }
    for row in report.rows:
        day = row["occurred_at"].astimezone(KST).date()
        grouped[day].append(
            {
                **row,
                "occurred_at": row["occurred_at"].isoformat(),
                "updated_at": row["updated_at"].isoformat(),
                **{field: format(row[field], "f") for field in ("gross", "fee", "net")},
            }
        )
    count = 0
    stamp = report.refreshed_at
    for day, entries in grouped.items():
        record = db.get(PayPalDay, (cfg.account, day))
        if record is None:
            record = PayPalDay(account=cfg.account, day=day)
            db.add(record)
        else:
            previous = _unpack(record)
            if _utc(record.attempted_at) > at:
                count += len(previous.rows)
                continue
            # PayPal replicas can return different refresh times for identical
            # requests. Never roll a day back to an older provider snapshot.
            if not error and previous.refreshed_at and (not stamp or stamp < previous.refreshed_at):
                count += len(previous.rows)
                continue
        record.attempted_at, record.error = at, error
        if error is None:
            record.payload = encrypt(
                {"rows": entries, "refreshed_at": stamp.isoformat() if stamp else None},
                record.context,
            )
            record.synced_at = at
            count += len(entries)
    db.commit()
    return count


def sync(db: Session, cfg: Connection, start: date, end: date) -> int:
    at = now()
    until = min(midnight(end + timedelta(days=1)), at.replace(microsecond=0))
    db.commit()
    try:
        report = cfg.fetch(midnight(start), until)
    except paypal.PayPalError as exc:
        _save_days(db, cfg, start, end, at, paypal.Report([]), str(exc))
        raise
    if cfg.environment == "live":
        attach_orders(db, report.rows, start, end)
    for row in report.rows:
        row.pop("_paypal_invoice", None)
    return _save_days(db, cfg, start, end, at, report, None)


def _totals(rows: list[dict]) -> list[dict]:
    # The API returns balance-affecting movements only. T1110/P debits a hold
    # and T1111/D releases it. Dropping either status breaks reconciliation.
    sums: dict[str, dict[str, Decimal]] = {}
    with localcontext() as ctx:
        ctx.prec = 40
        for row in rows:
            bucket = sums.setdefault(
                row["currency"], dict.fromkeys(("income", "expense", "fee", "net"), Decimal(0))
            )
            gross = Decimal(row["gross"])
            bucket["income" if gross >= 0 else "expense"] += abs(gross)
            bucket["fee"] += Decimal(row["fee"])
            bucket["net"] += Decimal(row["net"])
    return [
        {"currency": code, **{key: format(value, "f") for key, value in amounts.items()}}
        for code, amounts in sorted(sums.items())
    ]


def journal(
    db: Session,
    cfg: Connection | None,
    start: date,
    end: date,
    direction: str | None,
    currency: str | None,
    q: str,
    page: int,
    page_size: int,
) -> dict:
    days = (
        db.scalars(
            select(PayPalDay).where(
                PayPalDay.account == cfg.account, PayPalDay.day.between(start, end)
            )
        ).all()
        if cfg
        else []
    )
    rows = []
    timestamps = []
    error = None
    for day in days:
        if day.error:
            error = day.error
        if day.payload and day.synced_at:
            timestamps.append(_utc(day.synced_at))
            rows.extend(_unpack(day).rows)
    currencies = sorted({row["currency"] for row in rows})
    needle = q.strip().casefold()
    rows = [
        row
        for row in rows
        if (not direction or row["direction"] == direction)
        and (not currency or row["currency"] == currency)
        and (not needle or any(needle in row.get(k, "").casefold() for k in SEARCH))
    ]
    rows.sort(
        key=lambda r: (r["occurred_at"], r["transaction_id"], r["event_code"], r["currency"]),
        reverse=True,
    )
    offset = (page - 1) * page_size
    return dict(
        configured=bool(cfg),
        environment=cfg.environment if cfg else "live",
        orders_unavailable=any(row.get("orders_unavailable") for row in rows),
        complete=len(timestamps) == (end - start).days + 1,
        synced_at=max(timestamps, default=None),
        error=error,
        currencies=currencies,
        items=rows[offset : offset + page_size],
        total=len(rows),
        totals=_totals(rows),
    )


def refresh_recent() -> None:
    with SessionLocal() as db:
        cfg = connection(db)
        if cfg:
            sync(db, cfg, *period(None, None))


async def journal_loop() -> None:
    await asyncio.sleep(15)
    while True:
        try:
            await asyncio.to_thread(refresh_recent)
        except Exception as exc:
            logging.getLogger("crm").warning(
                "paypal.sync.failed", extra={"error_type": type(exc).__name__}
            )
        await asyncio.sleep(30 * 60)
