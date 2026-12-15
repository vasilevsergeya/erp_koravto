"""Korea Post 2026-04. Read the contract, submit only to R01-01 NewDEV."""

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


def apply_dev(credentials: Credentials, p: Parcel, sender: Sender, reference: str):
    payload = encrypt_request(credentials, fields(p, sender, reference))
    require_postpaid(credentials)
    with httpx.Client(
        timeout=httpx.Timeout(20, connect=5), trust_env=False, follow_redirects=False
    ) as client:
        response = client.post(
            DEV_URL, data={"key": credentials.key, "option": "001", "regData": payload}
        )
        response.raise_for_status()
        raw = response.content
    values = values_of(xml(raw).iter())
    if code := values.get("error_code"):
        # ERR-223 covers unrelated errors. Never expose the raw message with shipment data.
        if code == "ERR-223":
            hs = re.search(r"HSCODE\s*:\s*([0-9]{6,10})\b", values.get("message", ""))
            if hs and hs[1] == p.declaration.hs:
                raise Rejection(f"{code}. Проверьте HS-код {hs[1]} в списке товаров.")
        raise Rejection(code if re.fullmatch(r"ERR-[0-9]{3}", code) else "API")
    tracking = values.get("regino", "")
    prefix = "MG" if p.service == "31" else "PW"
    if values.get("orderno") != reference or not re.fullmatch(prefix + r"[0-9]{9}KR", tracking):
        raise ValueError("Unexpected development receipt")
    if values.get("prcpaymethcd") != POSTPAID:
        raise PaymentMismatch
    return {
        "tracking": tracking,
        "prcpaymethcd": POSTPAID,
        "receipt": values.get("receiveseq", "")[:14],
        "fee": values.get("prerecevprc", "")[:15],
        "office": values.get("treatporegipoengnm", "")[:60],
    }
