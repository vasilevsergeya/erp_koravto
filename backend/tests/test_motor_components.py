"""Synthetic component names exercise the keyword fallback without network calls."""

import pytest

from tests.test_market_replies import UNITS, added, draft, retail


@pytest.mark.parametrize(
    "part",
    [
        "motor de arranque", "motor del limpiaparabrisas", "motor de la calefacción",
        "motor de ventilador", "motor elevalunas", "motor de lavaparabrisas",
        "moteur de démarreur", "moteur d'essuie-glace avant", "moteur d’essuie-glaces",
        "moteur de chauffage", "moteur du ventilateur", "moteur de lève-vitre", "moteur de lave-glace",
        "мотор стартера", "мотор стеклоочистителя", "мотор печки", "мотор вентилятора",
        "мотор стеклоподъёмника", "мотор омывателя", "мотор заднего дворника",
    ],
)
def test_component_uses_normal_reply(part):
    reply = draft(part, labels={"templates": ["T32"]})
    assert reply["kind"] == "template" and list(reply["basis"]["templates"]) == ["T32"]


@pytest.mark.parametrize("part", ["motor para Hyundai", "мотор на Киа", "moteur", "мотор печки и мотор"])
def test_engine_remains_a_unit(part):
    retail(draft(part))


def test_explicit_classifier_kind_precedes_keyword_fallback():
    retail(draft("motor de arranque", labels={"part_kinds": ["unit"]}))


@pytest.mark.parametrize("name", ["door mirror", "outside rear view mirror", "outside rear-view mirrors"])
def test_external_mirror_uses_rhd_warning(name):
    reply = draft(name, country="GB", labels={"templates": ["T32"]})
    assert UNITS not in reply["basis"]["templates"]
    assert added(reply) == ["rhd"]
