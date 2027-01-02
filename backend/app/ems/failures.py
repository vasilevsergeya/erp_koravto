"""Public EMS diagnostics are built only from known labels and validated codes."""

import re
from xml.etree import ElementTree

import httpx

from app.core.security import encrypt

# The same error code can describe several different fields. Only identify a
# field when the carrier explicitly names it. Never interpolate user input.
_FIELDS = {
    "receiveaddr1": "регион получателя", "receiveaddr2": "город получателя",
    "receiveaddr3": "адрес получателя", "receivename": "имя получателя",
    "receivezipcode": "индекс получателя", "receivetelno": "телефон получателя",
    "receivemail": "электронную почту получателя", "sender": "имя отправителя",
    "senderzipcode": "индекс отправителя", "senderaddr1": "адрес отправителя",
    "senderaddr2": "город отправителя", "senderaddr3": "регион отправителя",
    "totweight": "вес посылки", "countrycd": "код страны", "premiumcd": "вид доставки",
    "boxlength": "длину коробки", "boxwidth": "ширину коробки", "boxheight": "высоту коробки",
    "contents": "описание товара", "apprno": "номер договора", "custno": "номер клиента",
    "currunitcd": "валюту", "orderno": "номер заявки", "vatdscrnno": "налоговый номер",
}


def postal_reason(code: str, message: str) -> str:
    if "한도무게" in message:
        return "Проверьте предельный вес для страны назначения."
    if "배송장애" in message:
        return "Проверьте ограничения доставки в страну назначения."
    fields = re.findall(r"(?<![a-z0-9_])[a-z][a-z0-9_]*(?![a-z0-9_])", message.lower())
    if field := next((_FIELDS[key] for key in fields if key in _FIELDS), None):
        return f"Проверьте {field}."
    return {
        "ERR-004": "Не указана валюта декларации.",
        "ERR-006": "Проверьте валюту декларации для страны назначения.",
        "ERR-111": "Не заполнено обязательное поле.",
        "ERR-122": "Проверьте формат данных заявки.",
        "ERR-123": "Проверьте длину и допустимые значения полей заявки.",
        "ERR-125": "По запросу нет данных.",
        "ERR-222": "Проверьте налоговый идентификатор для страны назначения.",
        "ERR-223": "Проверьте данные заявки.",
        "ERR-322": "Проверьте налоговый идентификатор получателя.",
        "ERR-423": "Проверьте доступность выбранной услуги в стране назначения.",
    }.get(code, "")


class PostalError(ValueError):
    """Unconfirmed by default. Only the two explicit subclasses release a lock."""

    def __init__(self, code: str, reason: str = "", *, status=None, details=None):
        self.code = code
        self.reason = reason
        self.status = status
        # May contain customer data. Excluded from str/repr, API and application logs.
        self.details = details or {}
        super().__init__(f"{code}. {reason}" if reason else code)


class Rejection(PostalError):
    """The endpoint explicitly rejected the request."""


class ContractError(PostalError):
    """The contract check failed before the registration call."""


class PaymentMismatch(PostalError):
    def __init__(self, *, status=None, details=None):
        super().__init__("PAYMENT_MISMATCH", "EMS не подтвердила постоплату 요금후납.",
                         status=status, details=details)


def technical_error(exc: Exception, *, contract=False, status=None) -> PostalError:
    if isinstance(exc, PostalError):
        return exc
    # Exception strings can include a URL, a key, XML or a full parcel.
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    if status is not None and not 200 <= status < 300:
        code, reason = "HTTP_ERROR", "Почтовый сервис вернул ошибку HTTP."
    elif isinstance(exc, httpx.ConnectTimeout):
        code, reason = "CONNECT_TIMEOUT", "Истекло время подключения к EMS."
    elif isinstance(exc, httpx.ReadTimeout):
        code, reason = "READ_TIMEOUT", "Истекло время ожидания ответа EMS."
    elif isinstance(exc, httpx.WriteTimeout):
        code, reason = "WRITE_TIMEOUT", "Истекло время передачи запроса в EMS."
    elif isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        code, reason = "TIMEOUT", "Истекло время запроса к EMS."
    elif isinstance(exc, (OSError, httpx.RequestError)):
        code, reason = "CONNECTION_ERROR", "Сбой связи с EMS."
    elif isinstance(exc, ElementTree.ParseError):
        code, reason = "INVALID_XML", "Не удалось разобрать XML от EMS."
    else:
        code, reason = "INTERNAL_ERROR", "Не удалось обработать заявку EMS."
    kind = ContractError if contract else PostalError
    return kind(code, reason, status=status, details={"exception": type(exc).__name__})


def save_failure(record, problem: PostalError, credentials):
    """Persist together with the existing state transition, without altering the request."""
    contract = isinstance(problem, ContractError)
    if contract:
        prefix = "Проверка договора. Заявка не отправлена."
    elif isinstance(problem, Rejection):
        prefix = "Korea Post отклонила заявку. Код"
    else:
        prefix = "Регистрация EMS не подтверждена."
    title = f"{prefix} {problem}".rstrip(".") + "."
    if problem.status is not None and not 200 <= problem.status < 300:
        title += f" HTTP {problem.status}."
    diagnostic = {
        "stage": "C01-02" if contract else "R01-01",
        "code": problem.code, "http_status": problem.status, "reason": problem.reason,
        "summary": title + (
            " Сверьте заявку с Korea Post. Повтор отключён." if record.state == "uncertain" else ""
        ),
    }
    if problem.details:
        # Keep the original error fields under the same protection as the parcel.
        # Do not keep full responses, request parameters or echoed API credentials.
        secrets = sorted(credentials.model_dump().values(), key=len, reverse=True)

        def redact(value):
            for secret in secrets:
                if secret:
                    value = value.replace(secret, "[скрыто]")
            return re.sub(r"(?i)\b(?:regData|regkey|key)\s*=\s*[^&\s]+", "[скрыто]", value)

        private = {k: redact(v) for k, v in problem.details.items()}
        diagnostic["protected"] = encrypt(private, "ems.failure:" + record.id)
    record.receipt = {**record.receipt, "failure": diagnostic}
    # Legacy HS matching uses this bounded column. The API reads the full summary.
    record.error = title[:100]
