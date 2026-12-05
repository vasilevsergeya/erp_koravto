# Решения владельца 26–28 · Проверка шага 2

## Границы проверки

Каталог и 1С имитировались синтетическими записями. Классификацию, генерацию ответа Renault и контрольный перевод выполняла реальная gpt-6-luna. Английские ответы ниже собраны функцией, которую вызывает обработчик черновиков. Сообщения клиентам не отправлялись.

## Одиночные номера

В примерах порог года равен 2012, порог цены — 300 USD. Для Renault с подтверждённым положительным остатком сохраняется генерация по фактам (случай 62).

### Вид 1 · T33

```text
Hello!
Thank you for your request.
SX10000002 — FILTER
Price: USD 27.50, excluding shipping and import duties.
This part is available from our suppliers in Korea. We order it from Hyundai Mobis Korea after your order. It normally takes 5–10 business days to reach our warehouse, and the delivery time starts on the day we ship.
Please confirm that you need this part, and we will send you a link to the product or a PayPal invoice.
If you are not sure about the part number, please send us your VIN and we will check it before you order.
```

### Вид 2 · T34

```text
Hello!
Thank you for your request.
SX10000004 — FILTER
Price: USD 299.00, excluding shipping and import duties.
Unfortunately, this part is currently not available from Hyundai Mobis or its dealers in Korea.
Here is what we can do for you:
• look for a used original part with the same number: https://korean.parts/p/global?q=SX10000004
• check by your VIN whether Mobis lists a replacement part number.
Please let us know which option you prefer.
```

### Вид 3 · T60

```text
Hello!
Thank you for your request.
SX10000001 — FILTER
Price: USD 300.00, excluding shipping and import duties.
This part is most likely not available at warehouses in Korea at the moment, but we will check with our suppliers.
We will write to you here with the result within 2 business days.
```

### Вид 4 · T59

```text
Hello!
Thank you for your request.
SX10000006 — FILTER
Price: USD 100.00, excluding shipping and import duties.
We need to check the availability of this part with our suppliers in Korea.
We will write to you here with the result within 2 business days.
```

### Вид 5 · T62

```text
Hello!
Thank you for your request.
SX10000005 is not available on the Korean domestic market.
Please send us your VIN, and we will check the part number for your vehicle.
```

### Вид 6 · T63

```text
Hello!
Thank you for your request.
We will check the price and availability of SX10000003 and write to you here within 2 business days.
```

## Список T61

Случай 65. Порядок видов в запросе — 3, 1, 6, 2, 5, 4. Все четыре подтверждённые цены и все шесть заключительных фраз присутствуют.

```text
Hello!
Thank you for your request.
• SX10000001 — FILTER — USD 300.00, most likely not available at warehouses in Korea at the moment, but we will check with our suppliers
• SX10000002 — FILTER — USD 27.50, available from our suppliers in Korea
• SX10000003 — we will check the price and availability
• SX10000004 — FILTER — USD 299.00, currently not available from Hyundai Mobis or its dealers in Korea
• SX10000005 — not available on the Korean domestic market
• SX10000006 — FILTER — USD 100.00, we need to check availability with our suppliers in Korea
Prices exclude shipping and import duties.
We order available parts from our suppliers in Korea after your order. They normally take 5–10 business days to reach our warehouse, and the delivery time starts on the day we ship.
We will write to you here with the result of the check within 2 business days.
For parts that are currently not available, we can look for a used original part with the same number or check by your VIN whether Mobis lists a replacement part number.
If a part number is not available on the Korean domestic market, please send us your VIN and we will check the part number for your vehicle.
Please confirm which parts you need, and we will send you a link to the product or a PayPal invoice.
```

**Панель менеджера**

- Запросить поставщиков: SX10000001, SX10000003, SX10000006.
- Номер не найден в каталогах: SX10000005.
- Каталог не ответил: SX10000003.
- Не хватает: стоимость доставки.

## Карточки шаблонов

Английские тексты T34, T59–T63 хранятся посимвольно в [данных миграции](../../backend/app/template_data/replies_decisions_26_28.json). У всех шести карточек вид обращения «вопрос», категория «Наличие и цена», группа «по подтверждённому факту». Все активны.

### T34 · Part unavailable — what we can offer instead

- Редакция 3, правила 20.
- Условие. Год начала выпуска известен и не позже порога. Итоговая цена строго ниже порога.
- Подтверждённые факты. Оба запроса Mobis успешны. Есть положительная цена продажи, оба списка магазинов пусты. Год берётся из newest_year общего каталога.
- Исключения. В остальных случаях применяются виды 1 и 3–6. Renault сюда не относится.
- Отметка менеджеру. Нет.

### T59 · Availability check — we will reply with the result

- Редакция 3, правила 20, 21.
- Условие. Цена ниже порога. Год позже порога либо неизвестен, включая отсутствие номера в общем каталоге.
- Подтверждённые факты. Mobis успешно вернул положительную цену и пустые списки магазинов, либо Renault вернул цену и нулевой или неизвестный остаток. Год Renault считается неизвестным.
- Исключения. Подтверждённое наличие, цена на пороге или выше, условия T34, отсутствие цены или ошибка каталога.
- Отметка менеджеру. запросить поставщиков

### T60 · Part most likely unavailable — we will check and reply

- Редакция 2, правила 20, 21.
- Условие. Цена равна порогу или выше независимо от года модели.
- Подтверждённые факты. Mobis успешно вернул положительную цену и пустые списки магазинов, либо Renault вернул цену и нулевой или неизвестный остаток.
- Исключения. Подтверждённое наличие, цена ниже порога, отсутствие цены или ошибка каталога.
- Отметка менеджеру. запросить поставщиков

### T61 · Price and availability by part number

- Редакция 1, правила 20, 21.
- Условие. В блоке два и более полных номера и запрос цены или наличия.
- Подтверждённые факты. Для каждого номера код определяет один из шести видов. Общий отказ даёт вид 6 для каждого номера.
- Исключения. Один номер, запрет или отсутствие запроса цены и наличия.
- Отметка менеджеру. По номерам видов 3, 4 и 6.

### T62 · Part unavailable on the Korean domestic market

- Редакция 1, правила 20, 21.
- Условие. Один полный номер, поиск завершён, номер не найден.
- Подтверждённые факты. Renault подтвердил отсутствие номера. Для номера без точки оба запроса Mobis успешны, у обеих марок нет цены и магазинов.
- Исключения. Любая ошибка, отсутствие цены при наличии магазинов или ответ Renault с карточкой без цены.
- Отметка менеджеру. Нет.

### T63 · Price and availability require a check

- Редакция 1, правила 20, 21.
- Условие. Один полный номер, результат проверки неполон или противоречив.
- Подтверждённые факты. Ошибка или тайм-аут, неполный или неверный ответ, непрочитанный общий каталог, магазины без цены либо карточка Renault без цены.
- Исключения. Успешная проверка с положительной ценой или подтверждённое отсутствие номера.
- Отметка менеджеру. запросить поставщиков

## Правка менеджером

По уточнению владельца расширенная правка действует для T61. Проверялись сохранённое тело исходящего сообщения и HTTP-ответ штатного обработчика в изолированной ERP. Сетевой транспорт клиентов отключён.

| Проверка | Фактический результат |
|---|---|
| T61, добавлены сумма и ссылка между строками | Разрешено |
| T61, удалена вся строка детали с ценой | Разрешено |
| T61, строка детали заменена собственной заметкой о доставке | Разрешено |
| T61, удалена вся фраза со сроком | Разрешено |
| T61, изменена цена | Отклонено |
| T61, удалена только цена | Отклонено |
| T61, изменён номер | Отклонено |
| T33, изменён номер | Отклонено |
| T33, дописана стоимость доставки | Отклонено по уточнению владельца |

## Миграция

В отдельной PostgreSQL проверена последовательность 59 → 62 → 59 → 62. После отката коды, редакции, тексты и названия всех 59 исходных карточек совпали. Повторное применение восстановило те же 62 карточки. В рабочей базе запросом только для чтения 05.12.2026 подтверждены 59 шаблонов с кодом, T34/2, T59/2, T60/1, коды T61–T63 свободны. Эту сверку требуется повторить непосредственно перед согласованной выкладкой.


## Проверки приложения

Все 158 автоматических проверок в шести модулях прошли на изолированной PostgreSQL и Redis. В это число входят девять проверок отправки через API из таблицы выше. Проверялись сохранённое сообщение при разрешённой правке и отказ с кодом `template_values` при запрещённой. Сборка веб-интерфейса прошла.

В ходе предварительных прогонов модель иногда выбирала T54 для запроса точной суммы по списку и иногда принимала просьбу выставить счёт или доставить деталь за запрос её цены. Для этих случаев добавлены проверки. В одиночном вопросе о стоимости доставки без заказа и без специальных условий сохраняется T54.

## Три полных прогона на gpt-6-luna

Каждый прогон начинался с отдельного процесса. Все 77 вопросов были синтетическими. Результаты и ожидаемые коды не передавались модели. Сверялись исходы, выбор шаблонов и дополнительные условия случаев, включая порядок номеров, состав фраз, цены и отметки менеджеру.

| Прогон | Прошли | Расхождения | Вызовы модели | Входные токены | Выходные токены |
|---:|---:|---:|---:|---:|---:|
| 1 | 77/77 | 0 | 78 | 202898 | 16178 |
| 2 | 77/77 | 0 | 78 | 202898 | 16283 |
| 3 | 77/77 | 0 | 78 | 202898 | 16687 |

### Результаты по случаям

Знак ✓ означает совпадение с проверками соответствующего случая. У исхода «Нужен человек» указана причина или подсказка. В случае 77 список вариантов и подсказок сверялся целиком, первым вариантом во всех трёх прогонах был T61.

| Случай | Результат | Прогон 1 | Прогон 2 | Прогон 3 |
|---:|---|:---:|:---:|:---:|
| 1 | Шаблон · T32 | ✓ | ✓ | ✓ |
| 2 | Нужен человек · photo_only | ✓ | ✓ | ✓ |
| 3 | Шаблон · T29 | ✓ | ✓ | ✓ |
| 4 | Нужен человек · missing_compatibility,price | ✓ | ✓ | ✓ |
| 5 | Шаблон · T21 | ✓ | ✓ | ✓ |
| 6 | Нужен человек · rule_55 | ✓ | ✓ | ✓ |
| 7 | Шаблон · T14 | ✓ | ✓ | ✓ |
| 8 | Шаблон · T54 | ✓ | ✓ | ✓ |
| 9 | Шаблон · T15 | ✓ | ✓ | ✓ |
| 10 | Шаблон · T16 | ✓ | ✓ | ✓ |
| 11 | Шаблон · T10 | ✓ | ✓ | ✓ |
| 12 | Нужен человек · delay_complaint | ✓ | ✓ | ✓ |
| 13 | Шаблон · T19 | ✓ | ✓ | ✓ |
| 14 | Шаблон · T36 | ✓ | ✓ | ✓ |
| 15 | Нужен человек · rule_56 | ✓ | ✓ | ✓ |
| 16 | Шаблон · T33 | ✓ | ✓ | ✓ |
| 17 | Шаблон · T51 | ✓ | ✓ | ✓ |
| 18 | Шаблон · T35 | ✓ | ✓ | ✓ |
| 19 | Шаблон · T36 | ✓ | ✓ | ✓ |
| 20 | Шаблон · T41 | ✓ | ✓ | ✓ |
| 21 | Шаблон · T42 | ✓ | ✓ | ✓ |
| 22 | Шаблон · T49 | ✓ | ✓ | ✓ |
| 23 | Шаблон · T50 | ✓ | ✓ | ✓ |
| 24 | Шаблон · T48 | ✓ | ✓ | ✓ |
| 25 | Шаблон · T45 | ✓ | ✓ | ✓ |
| 26 | Шаблон · T46 | ✓ | ✓ | ✓ |
| 27 | Шаблон · T47 | ✓ | ✓ | ✓ |
| 28 | Шаблон · T43 | ✓ | ✓ | ✓ |
| 29 | Шаблон · T53 | ✓ | ✓ | ✓ |
| 30 | Нужен человек · T36 · rule_55 | ✓ | ✓ | ✓ |
| 31 | Шаблон · T56 | ✓ | ✓ | ✓ |
| 32 | Шаблон · T56 | ✓ | ✓ | ✓ |
| 33 | Шаблон · T57 | ✓ | ✓ | ✓ |
| 34 | Нужен человек · missing_compatibility | ✓ | ✓ | ✓ |
| 35 | Шаблон · T63 | ✓ | ✓ | ✓ |
| 36 | Шаблон · T34 | ✓ | ✓ | ✓ |
| 37 | Шаблон · T60 | ✓ | ✓ | ✓ |
| 38 | Шаблон · T61 | ✓ | ✓ | ✓ |
| 39 | Шаблон · T62 | ✓ | ✓ | ✓ |
| 40 | Нужен человек · tracking_disabled | ✓ | ✓ | ✓ |
| 41 | Нужен человек · ambiguous_order | ✓ | ✓ | ✓ |
| 42 | Нужен человек · onec_stale | ✓ | ✓ | ✓ |
| 43 | Шаблон · T58 | ✓ | ✓ | ✓ |
| 44 | Шаблон · T56 | ✓ | ✓ | ✓ |
| 45 | Нужен человек · product_page_price | ✓ | ✓ | ✓ |
| 46 | Шаблон · T36 | ✓ | ✓ | ✓ |
| 47 | Варианты · T41, T49 | ✓ | ✓ | ✓ |
| 48 | Варианты · T46 | ✓ | ✓ | ✓ |
| 49 | Генерация | ✓ | ✓ | ✓ |
| 50 | Нужен человек · situation_rules | ✓ | ✓ | ✓ |
| 51 | Нужен человек · rule_57 | ✓ | ✓ | ✓ |
| 52 | Нужен человек · rule_60 | ✓ | ✓ | ✓ |
| 53 | Нужен человек · block_too_long | ✓ | ✓ | ✓ |
| 54 | Нужен человек · T41, T48, T49, T50 · too_many_templates | ✓ | ✓ | ✓ |
| 55 | Шаблон · T59 | ✓ | ✓ | ✓ |
| 56 | Шаблон · T59 | ✓ | ✓ | ✓ |
| 57 | Шаблон · T63 | ✓ | ✓ | ✓ |
| 58 | Шаблон · T33 | ✓ | ✓ | ✓ |
| 59 | Шаблон · T33 | ✓ | ✓ | ✓ |
| 60 | Шаблон · T63 | ✓ | ✓ | ✓ |
| 61 | Нужен человек · delay_complaint | ✓ | ✓ | ✓ |
| 62 | Генерация | ✓ | ✓ | ✓ |
| 63 | Шаблон · T62 | ✓ | ✓ | ✓ |
| 64 | Шаблон · T63 | ✓ | ✓ | ✓ |
| 65 | Шаблон · T61 | ✓ | ✓ | ✓ |
| 66 | Шаблон · T61 | ✓ | ✓ | ✓ |
| 67 | Шаблон · T61 | ✓ | ✓ | ✓ |
| 68 | Шаблон · T61 | ✓ | ✓ | ✓ |
| 69 | Шаблон · T33 | ✓ | ✓ | ✓ |
| 70 | Шаблон · T62 | ✓ | ✓ | ✓ |
| 71 | Шаблон · T59 | ✓ | ✓ | ✓ |
| 72 | Шаблон · T62 | ✓ | ✓ | ✓ |
| 73 | Шаблон · T33 | ✓ | ✓ | ✓ |
| 74 | Нужен человек · missing_compatibility,shipping_cost | ✓ | ✓ | ✓ |
| 75 | Нужен человек · rule_57 | ✓ | ✓ | ✓ |
| 76 | Варианты · T47, T61 | ✓ | ✓ | ✓ |
| 77 | Варианты · T41, T48, T61 | ✓ | ✓ | ✓ |
