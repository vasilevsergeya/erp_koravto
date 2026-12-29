"""Private diagnostics. No supplier exceptions or network details in reply text."""

from app.services.catalog_jobs import PAUSED, TRANSIENT
from app.services.supplier_facts import CatalogKind

CONNECTION = PAUSED | TRANSIENT | {"batch_timeout", "interrupted", "wait_limit"}
SHORT = {
    1: "Mobis не ответил, проверьте вручную: ",
    2: "Данные Mobis неполные, проверьте: ",
    3: "Нет в каталоге: ",
    4: "Нет у дилеров, запросить поставщиков: ",
}
PANEL = {
    1: "Mobis не ответил: ошибка подключения. Цена и наличие не проверены, проверьте вручную: {}",
    2: "Данные Mobis неполные или устарели. Цена или наличие не подтверждены, проверьте вручную: {}",
    3: "Каталог ответил, что такого номера нет: {}. На внутреннем рынке Кореи этой детали нет. "
    "Если это номер KGM, GM или Bosch, запросите поставщиков",
    4: "Mobis ответил: в каталоге есть, у дилеров нет. Запросите поставщиков: {}",
}


def supplier_note(numbers, limit=None, prefix=SHORT[4]):
    note = prefix + ", ".join(numbers)
    if limit is None or len(note) <= limit:
        return note
    shown = []
    for index, number in enumerate(numbers):
        remaining = len(numbers) - index - 1
        candidate = prefix + ", ".join([*shown, number]) + f" (ещё {remaining})"
        if len(candidate) > limit:
            break
        shown.append(number)
    return prefix + ", ".join(shown) + f" (ещё {len(numbers) - len(shown)})"


def diagnostics(answers, quotes):
    groups, failures, retry = {}, {}, []
    for a, q in zip(answers, quotes, strict=True):
        renault = a.renault or "." in a.number or q.get("failed_source") == "renault"
        minutes = 0
        if a.kind == CatalogKind.CHECK_PRICE:
            error = next(
                (r for r in q.get("mobis", {}).values() if r.get("state") == "error"), None
            )
            if error is None and q.get("renault"):
                error, renault = q["renault"], True
            code = (error or q).get("error_code", "incomplete")
            failures[a.number] = {"code": code, "last": q.get("last_error_code", code)}
            group = 1 if code in CONNECTION else 2
            if group == 1:
                retry.append(a.number)
            if code == "wait_limit":
                minutes = q["wait_minutes"]
        elif a.kind == CatalogKind.NOT_FOUND:
            group = 3
        elif a.kind in (CatalogKind.LIKELY_UNAVAILABLE, CatalogKind.CHECK_STOCK):
            group = 4
        else:
            continue
        groups.setdefault((group, renault, minutes), []).append(a.number)
    if not groups:
        return {}
    notes, reason = [], ""
    for (group, renault, minutes), numbers in sorted(groups.items(), key=lambda item: item[0][0]):
        template, short = PANEL[group], SHORT[group]
        if minutes:
            template = template.replace("не ответил", f"не отвечал {minutes} минут")
        if renault:
            template = template.replace("Mobis", "каталог Renault")
            short = short.replace("Mobis", "каталог Renault")
        notes.append(template.format(", ".join(numbers)))
        reason = reason or supplier_note(numbers, 100, short)
    return dict(
        manager_note="\n".join(notes),
        human_reason=reason,
        catalog_failures=failures,
        retry_numbers=retry,
    )
