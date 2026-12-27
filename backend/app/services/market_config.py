"""Editable assistant defaults. No vehicle information is inferred from a price."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.template_data.market_catalog import NAMES, PREFIXES

RHD_COUNTRIES = """GB IE MT CY IM JE GG
IN PK BD LK NP BT MV TH MY SG ID BN TL JP HK MO
AU NZ PG FJ SB WS TO TV KI NR
ZA NA BW ZW ZM MW MZ TZ KE UG LS SZ MU SC
JM TT BB BS GY SR AG DM GD KN LC VC KY BM VG AI MS TC FK""".split()
GROUPS = {
    "dashboard": "Торпедо",
    "headlights": "Фары",
    "steering": "Рулевой механизм и колонка",
    "switches": "Подрулевые переключатели",
    "mirrors": "Наружные зеркала",
    "interior": "Передняя панель и салон",
    "wipers": "Стеклоочиститель",
    "subframe": "Передний подрамник",
}
Name = Annotated[str, Field(min_length=1, max_length=128, pattern=r"\w")]
Prefix = Annotated[str, Field(pattern=r"^[A-Z0-9.]{5}$")]
Country = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class PartGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,40}$")
    title: str = Field(min_length=1, max_length=100)
    kind: Literal['market', 'rhd']
    names: list[Name] = Field(max_length=2000)
    prefixes: list[Prefix] = Field(max_length=2000)
    enabled: bool = True

    @model_validator(mode="after")
    def check_rules(self):
        if not self.title.strip() or not (self.names or self.prefixes):
            raise ValueError("Укажите группу и название детали или начало номера")
        return self


def part_groups():
    return [PartGroup(key=k, title=title, kind="market" if k == "dashboard" else "rhd",
                      names=NAMES[k], prefixes=PREFIXES[k]) for k, title in GROUPS.items()]
