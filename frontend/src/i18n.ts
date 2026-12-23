import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
void i18n.use(initReactI18next).init({lng:'ru', fallbackLng:'ru', interpolation:{escapeValue:false}, resources:{ru:{translation:{
  brand:'KORAVTO', workspace:'Рабочее пространство', inbox:'Диалоги', boards:'Задачи', customers:'Клиенты', customersHint:'Общая карточка, диалоги и история работы', settings:'Настройки',
  logout:'Выйти', login:'Войти', email:'Email', password:'Пароль', signIn:'Вход в CRM', signInHint:'Клиенты, сообщения и работа команды — в одном месте.',
  authTag:'ДОСТУП ДЛЯ КОМАНДЫ', security:'Защита аккаунта', passwordTitle:'Создайте постоянный пароль', passwordHint:'Не менее 7 символов. Временный пароль после смены перестанет действовать.',
  newPassword:'Новый пароль', savePassword:'Сохранить пароль',
  loading:'Загрузка…', connected:'Система работает', degraded:'Есть неполадки', checking:'Проверяем соединение', version:'CRM / WORKSPACE',
  inboxHint:'Переписка с клиентами и работа команды', noDialogs:'Пока нет диалогов', noDialogsHint:'Подключите Wazzup в настройках. Новые сообщения появятся здесь автоматически.',
  openSettings:'Открыть настройки', chooseDialog:'Выберите диалог', chooseDialogHint:'Здесь появится переписка с клиентом.', incoming:'Клиент', phoneAuthor:'С телефона',
  waiting_us:'Ждёт ответа', waiting_customer:'Ждём клиента', attachment:'Скачать вложение', deleted:'Удалено', edited:'Изменено',
  receiveOnly:'На этом этапе доступен приём сообщений. Отправка будет подключена отдельно.',
  boardsHint:'Рабочие процессы вашей команды', boardsStage:'Доски подготовлены. Создание и ведение задач — следующий этап.', terminal:'Завершающий статус',
  settingsHint:'Подключения и защищённые настройки системы', wazzup:'WhatsApp / Wazzup', wazzupHint:'Подключите канал и включите доставку сообщений в CRM.',
  secretsHint:'Секреты хранятся зашифрованными. Сохранённые значения показываются только маской.', save:'Сохранить', saved:'Сохранено',
  configured:'Задан', notConfigured:'Не задан', replaceSecret:'Введите новое значение для замены', clearSecret:'Удалить значение',
  testConnection:'Проверить подключение', subscribe:'Подписать вебхуки', subscribed:'Подписка активна', notSubscribed:'Подписка не активна',
  noChannels:'Нет доступных каналов', lastTest:'Тестовый вебхук', lastWebhook:'Последний вебхук', pending:'В очереди', never:'Ещё не получен',
  otherSubscription:'Wazzup подключён к другой CRM. Замена подписки прекратит доставку вебхуков в неё. Продолжить?',
  eventLog:'Последние события', noEvents:'Событий пока нет', received:'Получено', processed:'Обработано', test:'Тест', error:'Повтор', failed:'Ошибка',
  futureIntegrations:'Ключи для следующих подключений', futureHint:'Значения можно сохранить заранее. Обработка через 1С, OpenAI и SMTP на этом этапе не включена.',
  'tasks.timezone':'Часовой пояс напоминаний (например, Asia/Seoul)', 'tasks.reminder_hour':'Час напоминания о просрочке (0–23)', 'tasks.workdays':'Рабочие дни (1 — пн, 7 — вс; через запятую)',
  'inbox.first_messages_per_hour':'Лимит первых сообщений новым номерам за час', 'inbox.auto_close_days':'Закрывать диалоги без сообщений через дней',
  'wazzup.api_key':'Ключ API Wazzup', 'wazzup.default_channel_id':'Канал по умолчанию', 'openai.api_key':'Ключ OpenAI',
  'onec.base_url':'Адрес сервиса 1С', 'onec.username':'Пользователь 1С', 'onec.password':'Пароль 1С', 'smtp.host':'Сервер SMTP', 'smtp.port':'Порт SMTP',
  'smtp.username':'Логин SMTP', 'smtp.password':'Пароль SMTP', 'smtp.from_email':'Email отправителя',
  networkError:'Не удалось связаться с сервером', loadError:'Не удалось загрузить данные', retry:'Повторить',
  more:'Загрузить ещё', securityFoot:'Защищённое соединение · вход по email и паролю'
}}}});
export default i18n;


i18n.addResourceBundle("ru","translation",{preferences:"Мои уведомления",preferencesHint:"Каналы, звук и история доставки",assistantTraining:"Обучение помощника",aiReport:"Отчёт AI",aiReportHint:"Решения менеджеров и расходы", "smtp.security":"Шифрование SMTP: starttls или ssl", "telegram.bot_token":"Токен Telegram-бота"},true,true);
i18n.addResourceBundle("en","translation",{preferences:"My notifications",preferencesHint:"Channels and delivery history",assistantTraining:"Assistant training",aiReport:"AI report",aiReportHint:"Decisions and usage", "smtp.security":"SMTP encryption: starttls or ssl", "telegram.bot_token":"Telegram bot token"},true,true);

i18n.addResourceBundle("ru", "translation", {
  procurement: "Закупки", suppliers: "Поставщики", supplyRequests: "Заявка на поставку",
  onecOrders: "Заказы", storeMenu:"Магазин",storeOrders:"Заказы",storeSettings:"Настройки магазина",
  directories: "Справочники", goodsGroup: "Товары и автомобили", partiesGroup: "Контрагенты", directoryTrade: "Продажи и закупки",
  partTypes: "Типы номенклатуры", carBrands: "Марки автомобилей", catalogModels: "Модели автомобилей", partMedia: "Фотографии и схемы",
  customerTypes: "Типы клиентов", customerSegments: "Сегменты клиентов", customerTags: "Теги клиентов",
  salesChannels: "Каналы продаж", orderStatuses: "Статусы заказов покупателей", procurementStatuses: "Статусы закупок",
  requestStatuses: "Статусы заявок поставщикам", currencies: "Валюты и курсы валют",
  nomenclature: "Номенклатура", mail: "Почта", shopifyCheckouts: "Брошенные корзины", "shopify.fuelparts_token": "Токен Shopify Admin API",
  "gmail.credentials": "Токен Gmail",
  partsPricing: "Ценообразование",
  partsPricingHint: "W — цена одной детали в вонах. Помощник использует эту формулу для Hyundai, Kia и Renault. Цена продажи округляется до центов.",
  "pricing.mobis_usd_formula": "Формула цены продажи в USD",
}, true, true);
i18n.addResourceBundle("en", "translation", {
  procurement: "Purchasing", suppliers: "Suppliers", supplyRequests: "Supply request",
  onecOrders: "Orders", storeMenu:"Shop",storeOrders:"Orders",storeSettings:"Shop settings",
  directories: "Directories", goodsGroup: "Products and vehicles", partiesGroup: "Counterparties", directoryTrade: "Sales and purchasing",
  partTypes: "Product types", carBrands: "Vehicle makes", catalogModels: "Vehicle models", partMedia: "Photos and diagrams",
  customerTypes: "Customer types", customerSegments: "Customer segments", customerTags: "Customer tags",
  salesChannels: "Sales channels", orderStatuses: "Customer order statuses", procurementStatuses: "Procurement statuses",
  requestStatuses: "Supplier request statuses", currencies: "Currencies and exchange rates",
  nomenclature: "Parts catalog", mail: "Mail", shopifyCheckouts: "Abandoned checkouts", "shopify.fuelparts_token": "Shopify Admin API token",
  "gmail.credentials": "Gmail token",
  partsPricing: "Pricing",
  partsPricingHint: "W is the unit price in KRW. The assistant uses this formula for Hyundai, Kia and Renault. The sale price is rounded to cents.",
  "pricing.mobis_usd_formula": "USD sale price formula",
}, true, true);

i18n.addResourceBundle("ru", "translation", {
  reportsMenu: "Отчеты", salesSummary: "Сводные продажи",
  financeMenu: "Финансы", paypalJournal: "Журнал PayPal",
  salesFrom: "С", salesTo: "По", salesChannel: "Канал продаж", salesAll: "Все каналы",
  salesUnknown: "Без канала", salesCurrencyUnknown: "Валюта не указана",
  salesGroup: "Разбивка", salesDays: "Дни", salesWeeks: "Недели", salesMonths: "Месяцы",
  salesRun: "Сформировать", salesInvalidRange: "Укажите даты начала и окончания в хронологическом порядке.",
  salesEmpty: "За выбранный период и канал продаж нет.", salesTotal: "Продажи за период",
  salesDocuments: "Накладных", salesPrevious: "Предыдущие столбцы", salesNext: "Следующие столбцы",
}, true, true);
i18n.addResourceBundle("en", "translation", {
  reportsMenu: "Reports", salesSummary: "Sales summary",
  financeMenu: "Finance", paypalJournal: "PayPal journal",
  salesFrom: "From", salesTo: "To", salesChannel: "Sales channel", salesAll: "All channels",
  salesUnknown: "Unassigned channel", salesCurrencyUnknown: "Unspecified currency",
  salesGroup: "Group by", salesDays: "Days", salesWeeks: "Weeks", salesMonths: "Months",
  salesRun: "Run report", salesInvalidRange: "Choose a start date and an end date in chronological order.",
  salesEmpty: "No sales for the selected period and channel.", salesTotal: "Sales for the period",
  salesDocuments: "Invoices", salesPrevious: "Previous bars", salesNext: "Next bars",
}, true, true);

i18n.addResourceBundle("ru","translation",{administration:"Администрирование",proxies:"Прокси"},true,true);
i18n.addResourceBundle("en","translation",{administration:"Administration",proxies:"Proxies"},true,true);
