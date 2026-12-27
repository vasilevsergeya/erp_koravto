"""Synthetic market evidence. No customer lookup or live numbers."""

from types import SimpleNamespace

import phonenumbers
import pytest

from app.services.market_country import explicit_drive, iso_country, market_customer


@pytest.mark.parametrize(("value", "code"), [
    ("  jp ", "JP"), ("Japan", "JP"), ("ЯПОНИЯ", "JP"), ("JPN", "JP"),
    ("UK", "GB"), ("United Kingdom", "GB"), ("ЮАР", "ZA"),
    ("Trinidad and Tobago", "TT"), ("Сейшельские острова", "SC"),
    ("United States Virgin Islands", "VI"), ("Virgin Islands, British", "VG"),
    ("Korea, Republic of", "KR"), ("Маврикий", "MU"),
    ("", ""), ("ZZ", ""), ("unknown", ""), ("GB or IE", ""), (None, ""),
])
def test_iso_country(value, code):
    assert iso_country(value) == code


@pytest.mark.parametrize(("words", "side"), [
    ("My car is RHD", "RHD"), ("left-hand drive", "LHD"),
    ("с правым рулём", "RHD"), ("У меня левый руль", "LHD"),
    ("El volante a la derecha", "RHD"), ("Volant à gauche", "LHD"),
    ("المقود على اليمين", "RHD"), ("右ハンドル", "RHD"), ("좌핸들", "LHD"),
    ("Right headlight", ""), ("левый поворотник", ""), ("It is not LHD", ""),
    ("My car is RHD, not LHD", "RHD"), ("RHD or LHD?", ""), ("sağdan direksiyon", "RHD"),
])
def test_explicit_steering_side(words, side):
    assert explicit_drive([words]) == side


def resolve(country="", client=None, region="", customer_type="retail", texts=()):
    phone = "" if not region else phonenumbers.format_number(
        phonenumbers.example_number(region), phonenumbers.PhoneNumberFormat.E164
    )
    customer = SimpleNamespace(country=country, customer_type=customer_type)
    return market_customer(SimpleNamespace(phone=phone), customer, texts, None,
                           snapshot=client or {"status": "not_found", "clients": []})


def test_204_partner_source():
    assert resolve(customer_type="partner")["partner"]
    assert not resolve(customer_type="cart")["partner"]


def test_217_218_declaration_takes_precedence_over_geography():
    assert resolve("GB", texts=["RHD", "actually LHD", "steering rack"])["drive"] == "LHD"
    assert resolve("DE", texts=["RHD", "steering rack"])["drive"] == "RHD"


def test_219_address_card_and_phone_priority():
    match = {"status": "matched", "clients": [{"Default_address_country": "Japan", "country": "DE"}]}
    assert resolve("GB", match, "US") == {
        "country": "JP", "source": "по данным 1С", "drive": "", "partner": False
    }
    match["clients"][0]["Default_address_country"] = "unknown"
    assert resolve("GB", match, "US")["country"] == "GB"
    assert resolve("", match, "MU")["country"] == "MU"
    assert resolve("", match, "MU")["source"] == "по коду телефона"


def test_220_no_country_guessing():
    multiple = {"status": "multiple", "clients": [], "candidates": [{"country": "AU"}]}
    assert resolve(client=multiple)["country"] == ""
    assert resolve("XX")["source"] == ""
    assert resolve(client={"status": "unavailable", "clients": [{"country": "JP"}]})["country"] == ""
