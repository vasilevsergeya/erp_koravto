"""Korea Post 2026-10, C01-02 and R01-01. Never retry registration."""

import re
from http.client import HTTPSConnection
from urllib.parse import urlencode
from xml.etree import ElementTree

import httpx
from cryptography.hazmat.decrepit.ciphers.algorithms import SEED
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.padding import PKCS7

from app.ems.parcel import Input, Parcel, Sender, fields

DEV_URL = "https://eship.epost.go.kr/api.EmsApplyInsertReceiveTempCmdNewDEV.ems"
PRODUCTION_URL = "https://eship.epost.go.kr/api.EmsApplyInsertReceiveTempCmdNew.ems"
POSTPAID = "12"


class Credentials(Input):
    key: str = ""
    security: str = ""
    customer: str = ""
    approval: str = ""

    def missing(self):
        return [
            label
            for value, pattern, label in (
                (self.key, r"[a-zA-Z0-9._\-]{1,30}", "Ключ API"),
                (self.security, r"[!-~]{16}", "Ключ шифрования 보안키 (16 байт)"),
                (self.customer, r"[0-9]{1,10}", "Номер клиента custno"),
                (self.approval, r"[A-Za-z0-9]{1,10}", "Договор apprno"),
            )
            if not re.fullmatch(pattern, value)
        ]


class Rejection(Exception):
    """The endpoint explicitly rejected the request."""


def encrypt_request(credentials: Credentials, values: dict[str, str], *, lookup=False):
    # Korea Post's field separators belong to the encrypted plaintext.
    data = {"custno": credentials.customer}
    if not lookup:
        data.update(apprno=credentials.approval, **values)
    if credentials.missing() or any(re.search(r"[=&\r\n]", value) for value in data.values()):
        raise ValueError("Invalid request")
    plaintext = "&".join(f"{key}={value}" for key, value in data.items()).encode("ascii")
    padder = PKCS7(128).padder()
    encryptor = Cipher(SEED(credentials.security.encode("ascii")), modes.ECB()).encryptor()
    return (
        encryptor.update(padder.update(plaintext) + padder.finalize()) + encryptor.finalize()
    ).hex()


def xml(raw):
    if len(raw) > 64000 or b"<!" in raw.upper().replace(b"<![CDATA[", b""):
        raise ValueError("Bad XML")
    return ElementTree.fromstring(raw)


def values_of(elements):
    return {el.tag.split("}")[-1].lower(): (el.text or "").strip() for el in elements}


class ContractError(Exception):
    """No registration was attempted. It is safe to retry after fixing the contract."""


def require_postpaid(credentials: Credentials):
    # C01-02. A POST may return HTML. Keep the GET query out of httpx request logs.
    params = urlencode({
        "regkey": credentials.key,
        "regData": encrypt_request(credentials, {}, lookup=True),
    })
    conn = HTTPSConnection("eship.epost.go.kr", timeout=10)
    try:
        conn.request("GET", "/api.EmsPrcPayMethodList.ems?" + params)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError
        root = xml(response.read(64001))
        contracts = [
            values_of(row) for row in root.iter()
            if row.tag.split("}")[-1].lower() == "contractinfo"
        ]
        methods = {
            row.get("prcpaymethcd") for row in contracts
            if row.get("apprno") == credentials.approval
        }
        if methods == {POSTPAID} and not values_of(root.iter()).get("error_code"):
            return
    except Exception:
        raise ContractError("Не удалось проверить договор Korea Post. Повторите проверку позже.") from None
    finally:
        conn.close()
    raise ContractError("Korea Post не подтвердила постоплату 요금후납 по выбранному договору.")


class PaymentMismatch(Exception):
    """Do not retry automatically when the postal receipt is already issued."""


def valid_track(service: str, tracking: str, *, production: bool) -> bool:
    # Non-document prefixes, manual notes 10 and 29. Never promote a DEV number.
    prefixes = {"31": "EG", "32": "UP"} if production else {"31": "MG", "32": "PW"}
    return service in prefixes and bool(re.fullmatch(prefixes[service] + r"[0-9]{9}KR", tracking))


def apply_dev(credentials: Credentials, p: Parcel, sender: Sender, reference: str):
    return _apply(credentials, p, sender, reference, production=False)


def apply_production(credentials: Credentials, p: Parcel, sender: Sender, reference: str):
    return _apply(credentials, p, sender, reference, production=True)


def _apply(credentials: Credentials, p: Parcel, sender: Sender, reference: str, *, production: bool):
    payload = encrypt_request(credentials, fields(p, sender, reference))
    require_postpaid(credentials)
    with httpx.Client(
        timeout=httpx.Timeout(20, connect=5), trust_env=False, follow_redirects=False
    ) as client:
        response = client.post(
            PRODUCTION_URL if production else DEV_URL,
            data={"key": credentials.key, "option": "001", "regData": payload},
        )
        response.raise_for_status()
        raw = response.content
    root = xml(raw)
    if production:
        for field in ("orderno", "regino", "prcpaymethcd", "error_code"):
            if sum(el.tag.split("}")[-1].lower() == field for el in root.iter()) > 1:
                raise ValueError("Ambiguous postal response")
    values = values_of(root.iter())
    if code := values.get("error_code"):
        if production and (
            any(values.get(k) for k in ("regino", "receiveseq", "reqno"))
            or code not in {"ERR-004", "ERR-006", "ERR-111", "ERR-122", "ERR-123",
                            "ERR-222", "ERR-223", "ERR-322", "ERR-423"}
        ):
            raise ValueError("Registration cannot be ruled out")
        # ERR-223 covers unrelated errors. Never expose the raw message with shipment data.
        if code == "ERR-223":
            hs = re.search(r"HSCODE\s*:\s*([0-9]{6,10})\b", values.get("message", ""))
            if hs and any(hs[1] == row.hs for row in p.items):
                raise Rejection(f"{code}. Проверьте HS-код {hs[1]} в таблице товаров EMS.")
        raise Rejection(code if re.fullmatch(r"ERR-[0-9]{3}", code) else "API")
    tracking = values.get("regino", "")
    if values.get("orderno") != reference or not valid_track(
        p.service, tracking, production=production
    ):
        raise ValueError("Unexpected postal receipt")
    if values.get("prcpaymethcd") != POSTPAID:
        raise PaymentMismatch
    return {
        "tracking": tracking,
        "prcpaymethcd": POSTPAID,
        "receipt": values.get("receiveseq", "")[:14],
        "reservation": values.get("reqno", "")[:16],
        "fee": values.get("prerecevprc", "")[:15],
        "office_code": values.get("treatporegipocd", "")[:7],
        "exchange": values.get("exchgpocd", "")[:10],
        "office": values.get("treatporegipoengnm", "")[:60],
    }
