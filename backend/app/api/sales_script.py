from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from app.api.auth import admin_user
from app.core.db import get_db
from app.models import QuickReply
from app.services.sales_script import General, Situation, activate, active, save

router = APIRouter(prefix="/api/ai/script", tags=["sales script"])


@router.get("")
def registry(user=Depends(admin_user), db=Depends(get_db)):
    versions = db.execute(
        text("SELECT * FROM ai_script_revisions ORDER BY code,version DESC")
    ).mappings()
    history = db.execute(text("SELECT * FROM ai_script_events ORDER BY id DESC")).mappings()
    conflicts = db.execute(
        text("SELECT * FROM ai_script_conflicts ORDER BY changed_at DESC")
    ).mappings()
    return {
        "active": active(db),
        "revisions": list(versions),
        "events": list(history),
        "conflicts": list(conflicts),
    }


class Conflict(BaseModel):
    left_code: str = Field(pattern=r"^S[0-9]+$")
    left_version: int = Field(ge=1)
    right_code: str = Field(pattern=r"^S[0-9]+$")
    right_version: int = Field(ge=1)
    resolved: bool = False


@router.post("/conflicts")
def conflict(data: Conflict, user=Depends(admin_user), db=Depends(get_db)):
    left, right = sorted(
        [(data.left_code, data.left_version), (data.right_code, data.right_version)]
    )
    if left[0] == right[0]:
        raise HTTPException(422, "Укажите два разных правила")
    params = dict(
        a=left[0], v=left[1], b=right[0], w=right[1], actor=user.id, resolved=data.resolved
    )
    count = db.scalar(
        text("SELECT count(*) FROM ai_script_revisions WHERE (code,version) IN ((:a,:v),(:b,:w))"),
        params,
    )
    if count != 2:
        raise HTTPException(404, "Редакция правила не найдена")
    db.execute(
        text("""INSERT INTO ai_script_conflicts(left_code,left_version,right_code,right_version,resolved,changed_by)
        VALUES (:a,:v,:b,:w,:resolved,:actor) ON CONFLICT(left_code,left_version,right_code,right_version)
        DO UPDATE SET resolved=excluded.resolved,changed_by=excluded.changed_by,changed_at=now()"""),
        params,
    )
    db.commit()
    return {"resolved": data.resolved}


class Edition(BaseModel):
    content: General | Situation
    previous_version: int = Field(ge=0)


@router.put("/{code}")
def revise(code: str, data: Edition, user=Depends(admin_user), db=Depends(get_db)):
    import re

    if isinstance(data.content, General) != (code == "general") or not (
        code == "general" or re.fullmatch(r"S[0-9]{2,6}|proposal-[a-f0-9-]{36}", code)
    ):
        raise HTTPException(422, "Проверьте код правила")
    if isinstance(data.content, Situation):
        valid = set(db.scalars(select(QuickReply.template_code)))
        if set(data.content.templates) - valid:
            raise HTTPException(422, "Неизвестный шаблон")
        if code.startswith("S") and not db.scalar(
            text("SELECT 1 FROM ai_script_revisions WHERE code=:c LIMIT 1"), {"c": code}
        ):
            raise HTTPException(422, "Новое правило сохраните как предложение")
    try:
        version = save(
            db, code, data.content.model_dump(mode="json"), user.id, data.previous_version
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    db.commit()
    return {"code": code, "version": version}


@router.post("/{code}/{version}/{action}")
def change(code: str, version: int, action: str, user=Depends(admin_user), db=Depends(get_db)):
    if action not in ("activate", "disable"):
        raise HTTPException(422, "Неизвестное действие")
    db.execute(text("SELECT pg_advisory_xact_lock(734062)"))
    row = db.scalar(
        text("SELECT content FROM ai_script_revisions WHERE code=:c AND version=:v"),
        {"c": code, "v": version},
    )
    if not row:
        raise HTTPException(404, "Редакция не найдена")
    if code.startswith("proposal-"):
        if action != "activate":
            raise HTTPException(422, "Предложение ещё не включено")
        assigned = (
            db.scalar(
                text(
                    "SELECT max(substring(code,2)::int) FROM ai_script_revisions WHERE code ~ '^S[0-9]+$'"
                )
            )
            or 0
        )
        # The mapping prevents a retry from approving the same proposal twice.
        source = code
        code = f"S{assigned + 1:02d}"
        prior = db.scalar(
            text(
                "SELECT target FROM audit_events WHERE action='ai.rule.approved' AND target LIKE :t LIMIT 1"
            ),
            {"t": source + "/%"},
        )
        if prior:
            return {"code": prior.split("/")[1], "version": 1}
        from app.models import AuditEvent

        db.add(AuditEvent(user_id=user.id, action="ai.rule.approved", target=source + "/" + code))
        version = save(db, code, row, user.id)
    activate(db, code, version, user.id, action)
    db.commit()
    return {"code": code, "version": version}
