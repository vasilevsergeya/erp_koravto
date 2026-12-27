from unittest.mock import MagicMock, Mock

import pytest

from app.api import proxies


@pytest.mark.parametrize(
    "reason,description,automatic",
    [
        ("three_failures", "3 ошибки подряд", True),
        ("five_failures", "5 ошибок подряд", True),
        ("slow", "3 ответа от 6 секунд", True),
        ("manual", "выключен администратором", False),
    ],
)
def test_proxy_alert_describes_reason_and_recovery(monkeypatch, reason, description, automatic):
    send = Mock()
    monkeypatch.setattr(proxies, "smtp_send", send)
    monkeypatch.setattr(proxies, "SessionLocal", MagicMock())
    monkeypatch.setattr(
        proxies, "smtp_settings", lambda db: {"host": "example.invalid", "from_email": "a@example.invalid"}
    )
    proxies.deliver(
        dict(proxy=1, endpoint="proxy.example", reason=reason, created=1700000000, id=1),
        "alerts@example.invalid",
    )
    send.assert_called_once()
    body = send.call_args.args[3]
    assert description in body
    assert ("Повторная проверка через 30 минут" in body) == automatic
    assert ("Автовозврат отключён" in body) != automatic
