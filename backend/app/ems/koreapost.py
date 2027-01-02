"""Korea Post 2026-10, C01-02 and R01-01. Never retry registration."""

import re
from http.client import HTTPSConnection
from urllib.parse import urlencode
from xml.etree import ElementTree

import httpx
from cryptography.hazmat.decrepit.ciphers.algorithms import SEED
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.padding import PKCS7

from app.ems.failures import (
    ContractError,
    PaymentMismatch,
    PostalError,
    Rejection,
    postal_reason,
    technical_error,
)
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


def _response(raw, status, *, contract=False, production=False):
    """Read only error fields even if a non-2xx response contains an EMS error."""
    kind = ContractError if contract else PostalError
    try:
        root = xml(raw)
    except (ValueError, ElementTree.ParseError, LookupError):
        if not 200 <= status < 300:
            raise kind("HTTP_ERROR", "Почтовый сервис вернул ошибку HTTP.", status=status) from None
        raise kind("INVALID_XML", "Некорректный ответ XML от EMS.", status=status) from None
    values = values_of(root.iter())
    # Preserve all error codes/messages in ambiguous replies, never the whole XML.
    details = {}
    for i, el in enumerate(root.iter()):
        name = el.tag.split("}")[-1].lower()
        if name in ("error_code", "message"):
            details[name if name not in details else f"{name}_{i}"] = (el.text or "").strip()
    unique = ("error_code",) if contract else (
        "orderno", "regino", "prcpaymethcd", "error_code", "reqno", "receiveseq",
    )
    if contract or production:
        for field in unique:
            if sum(el.tag.split("}")[-1].lower() == field for el in root.iter()) > 1:
                raise kind("DUPLICATE_FIELD", f"Поле {field} повторяется в ответе EMS.",
                           status=status, details=details)
    raw_code = values.get("error_code", "")
    code = raw_code if re.fullmatch(r"ERR-[0-9]{3}", raw_code) else ""
    if not 200 <= status < 300 or (contract and status != 200):
        raise kind(code or "HTTP_ERROR", postal_reason(code, values.get("message", "")),
                   status=status, details=details)
    if contract and raw_code:
        raise ContractError(code or "CONTRACT_ERROR", postal_reason(code, values.get("message", "")),
                            status=status, details=details)
    return root, values, details, code


def require_postpaid(credentials: Credentials):
    # C01-02. A POST may return HTML. Keep the GET query out of httpx request logs.
    params = urlencode({
        "regkey": credentials.key,
        "regData": encrypt_request(credentials, {}, lookup=True),
    })
    conn = HTTPSConnection("eship.epost.go.kr", timeout=10)
    status = None
    try:
        conn.request("GET", "/api.EmsPrcPayMethodList.ems?" + params)
        response = conn.getresponse()
        status = response.status
        root, _, details, _ = _response(response.read(64001), status, contract=True)
        contracts = [
            values_of(row) for row in root.iter()
            if row.tag.split("}")[-1].lower() == "contractinfo"
        ]
        methods = {
            row.get("prcpaymethcd") for row in contracts
            if row.get("apprno") == credentials.approval
        }
        if methods != {POSTPAID}:
            raise ContractError(
                "POSTPAID_UNCONFIRMED" if methods else "CONTRACT_NOT_FOUND",
                "Korea Post не подтвердила постоплату 요금후납 по выбранному договору."
                if methods else "В ответе EMS нет выбранного договора.",
                status=status, details=details,
            )
    except ContractError:
        raise
    except Exception as exc:
        raise technical_error(exc, contract=True, status=status) from None
    finally:
        conn.close()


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
        status = response.status_code
        _, values, details, code = _response(response.content, status, production=production)
    if values.get("error_code"):
        code = code or "API"
        message = values.get("message", "")
        reason = postal_reason(code, message)
        conflict = any(values.get(k) for k in ("regino", "receiveseq", "reqno"))
        if production and (
            conflict or code not in {"ERR-004", "ERR-006", "ERR-111", "ERR-122", "ERR-123",
                            "ERR-222", "ERR-223", "ERR-322", "ERR-423"}
        ):
            why = ("В ответе есть и ошибка, и номер регистрации." if conflict
                   else "Код не подтверждает отказ в регистрации.")
            raise PostalError(code, (reason + " " + why).strip(), status=status, details=details)
        if code == "ERR-223":
            hs = re.search(r"HSCODE\s*:\s*([0-9]{6,10})\b", message)
            if hs and any(hs[1] == row.hs for row in p.items):
                reason = f"Проверьте HS-код {hs[1]} в таблице товаров EMS."
        raise Rejection(code, reason, status=status, details=details)
    tracking = values.get("regino", "")
    if values.get("orderno") != reference:
        raise PostalError("ORDER_MISMATCH", "Номер заявки в ответе не совпал с отправленным.",
                          status=status, details=details)
    if not valid_track(p.service, tracking, production=production):
        raise PostalError("INVALID_TRACK" if tracking else "MISSING_TRACK",
                          "Некорректный трек для выбранного сервиса." if tracking
                          else "EMS не вернула трек.", status=status, details=details)
    if values.get("prcpaymethcd") != POSTPAID:
        raise PaymentMismatch(status=status, details=details)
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
