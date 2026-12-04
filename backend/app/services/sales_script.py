"""Immutable script revisions and activation history. Only activation changes the live script."""

import json
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

from app.services.reply_templates import SEED

FIELDS = ("situation", "answer", "avoid", "reason", "scope")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class GeneralRule(StrictModel):
    number: int = Field(ge=1, le=66)
    section: str = Field(min_length=1, max_length=100)
    rule: str = Field(min_length=1)
    source: str = Field(min_length=1, max_length=500)


class General(StrictModel):
    rules: list[GeneralRule]
    effective_date: date

    @model_validator(mode="after")
    def limits(self):
        if [r.number for r in self.rules] != list(range(1, 67)):
            raise ValueError("Нужны правила с 1 по 66 в порядке номеров")
        if sum(len(r.rule.split()) for r in self.rules) > 1200:
            raise ValueError("Общие правила превышают 1200 слов")
        return self


class Situation(StrictModel):
    title: str = Field(min_length=1, max_length=160)
    situation: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    avoid: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    public_reason: bool
    condition: Literal["", "korean_product"] = ""
    templates: list[str] = Field(max_length=60)
    questions: str = Field(min_length=1, max_length=6000)

    @model_validator(mode="after")
    def limits(self):
        if sum(len(getattr(self, f).split()) for f in FIELDS) > 100:
            raise ValueError("Правило превышает 100 слов")
        return self


def save(db, code, document, actor, expected=None):
    db.execute(text("SELECT pg_advisory_xact_lock(734062)"))
    last = db.scalar(
        text("SELECT coalesce(max(version),0) FROM ai_script_revisions WHERE code=:code"),
        {"code": code},
    )
    if expected is not None and last != expected:
        raise ValueError("Редакция изменилась")
    if last and db.scalar(
        text(
            "SELECT content=CAST(:data AS jsonb) FROM ai_script_revisions WHERE code=:code AND version=:v"
        ),
        {"code": code, "v": last, "data": json.dumps(document)},
    ):
        return last
    db.execute(
        text("""INSERT INTO ai_script_revisions(code,version,content,created_by)
        VALUES (:code,:v,CAST(:data AS jsonb),:actor)"""),
        {"code": code, "v": last + 1, "data": json.dumps(document), "actor": actor},
    )
    return last + 1


def activate(db, code, version, actor, action="activate"):
    db.execute(text("SELECT pg_advisory_xact_lock(734062)"))
    db.execute(
        text("""INSERT INTO ai_script_events(code,version,action,actor)
        VALUES (:code,:version,:action,:actor)"""),
        dict(code=code, version=version, action=action, actor=actor),
    )


def general_approved(db):
    return (
        db.scalar(
            text(
                "SELECT action FROM ai_script_events WHERE code='general' ORDER BY id DESC LIMIT 1"
            )
        )
        == "activate"
    )


def active(db):
    rows = db.execute(
        text("""SELECT e.code,e.version,r.content,e.created_at FROM
        (SELECT DISTINCT ON (code) * FROM ai_script_events ORDER BY code,id DESC) e
        JOIN ai_script_revisions r USING (code,version) WHERE e.action='activate' ORDER BY code""")
    ).mappings()
    return {
        r["code"]: dict(version=r["version"], content=r["content"], at=r["created_at"].isoformat())
        for r in rows
    }


def initial_script(db):
    source = json.loads(SEED.with_name("sales_script_v1.json").read_text())
    general = General(rules=source["general"], effective_date=date(2026, 12, 4))
    save(db, "general", general.model_dump(mode="json"), None)
    for code, fields in source["situations"].items():
        version = save(db, code, Situation(**fields).model_dump(), None)
        activate(db, code, version, None)
