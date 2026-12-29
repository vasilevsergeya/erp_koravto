"""Read-time recognition for existing and future Wazzup service messages."""
PREFIX = "=== SYSTEM WZ ==="
NOTICE = "Заглушка Wazzup: сообщение клиента не дошло до ERP. Проверьте его в Wazzup"
PARTIAL = "В переписке есть заглушка Wazzup: часть сообщений клиента не дошла до ERP. Проверьте в Wazzup"


def is_stub(message):
    return message.direction == "in" and (message.body or "").startswith(PREFIX)


def display(message):
    return NOTICE if is_stub(message) else message.body


def stub_policy(basis):
    from app.template_data.editions_0040 import T88

    basis["template_titles"]["T88"] = T88["title"]
    return {"suggestions": ["T88"], "manager_note": NOTICE, "human_reason": NOTICE}
