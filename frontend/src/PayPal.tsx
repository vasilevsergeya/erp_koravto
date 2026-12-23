/// <reference lib="es2023.intl" />
import { useState, type FormEvent } from "react";
import { Alert, Badge, Button, Loader, NativeSelect, PasswordInput, TextInput } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2, RefreshCw, Search, Settings, Wallet } from "lucide-react";
import { api, ApiError } from "./api";
import { DialogOrderDrawer, orderUuid } from "./OnecOrders";
import "./paypal.css";

type Environment = "live" | "sandbox";
type Connection = {
  configured: boolean;
  environment: Environment;
  client_id_hint: string;
};
const connectionPath = "/api/settings/paypal/connection";
const connectionKey = ["settings", "paypal"];
const journalKey = ["paypal-journal"];
function message(error: unknown) {
  return error instanceof ApiError ? error.message : "Не удалось связаться с ERP. Повторите попытку.";
}

export function PayPalSettings() {
  const cache = useQueryClient();
  const connection = useQuery({
    queryKey: connectionKey,
    queryFn: () => api<Connection>(connectionPath),
  });
  const [mode, setMode] = useState<Environment | null>(null);
  const [clientId, setId] = useState("");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const saved = connection.data;
  const environment = mode ?? saved?.environment ?? "live";
  const changedMode = environment !== saved?.environment;
  const dirty = changedMode || !!clientId || !!secret;
  const needsBoth = changedMode || !saved?.configured;
  const canSave = !!secret.trim() && (!needsBoth || !!clientId.trim());

  function clearFeedback() {
    setNotice("");
    setError("");
  }

  async function connect(action: "save" | "check") {
    setBusy(action);
    clearFeedback();
    try {
      if (action === "save") {
        const updated = await api<Connection>(connectionPath, "PUT", {
          environment,
          client_id: clientId.trim() || undefined,
          client_secret: secret.trim() || undefined,
        });
        cache.setQueryData(connectionKey, updated);
        cache.removeQueries({ queryKey: journalKey });
        setMode(null);
        setId("");
        setSecret("");
        setNotice("Подключение PayPal проверено. Данные сохранены.");
      } else {
        await api("/api/settings/paypal/check", "POST");
        setNotice("Подключение работает. PayPal разрешил чтение операций.");
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy("");
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (canSave && !busy) void connect("save");
  }

  return <section className="surface settings-card paypal-settings" id="paypal">
    <div className="card-heading">
      <span className="integration-icon"><Wallet /></span>
      <div>
        <h3>PayPal</h3>
        <p>Для чтения журнала приложению PayPal нужен доступ к Transaction Search.</p>
      </div>
      {saved && <Badge color={saved.configured ? "teal" : "gray"}>
        {saved.configured ? "Ключи сохранены" : "Не настроено"}
      </Badge>}
    </div>
    {connection.isPending && <Loader mt="md" size="sm" aria-label="Загрузка настроек PayPal" />}
    {connection.error && <Alert color="red" role="alert" mt="md">{message(connection.error)}
      <Button variant="subtle" onClick={() => void connection.refetch()}>Повторить</Button></Alert>}
    {saved && <form onSubmit={submit} onChange={clearFeedback}>
      <div className="paypal-fields">
        <NativeSelect label="Среда PayPal" value={environment} disabled={!!busy}
          data={[{value: "live", label: "Рабочая (Live)"}, {value: "sandbox", label: "Тестовая (Sandbox)"}]}
          onChange={e => setMode(e.currentTarget.value as Environment)} />
        <TextInput label="Client ID" value={clientId} onChange={e => setId(e.currentTarget.value)}
          disabled={!!busy} autoComplete="off" spellCheck={false} maxLength={512} required={needsBoth}
          placeholder={needsBoth ? "ID приложения" : saved.client_id_hint} />
        <PasswordInput label="Client Secret" value={secret} onChange={e => setSecret(e.currentTarget.value)}
          disabled={!!busy} autoComplete="new-password" maxLength={512} required={needsBoth || !!clientId}
          placeholder={needsBoth ? "Секрет приложения" : "••••••••"} />
      </div>
      <p className="paypal-hint">
        {changedMode ? "Для смены среды введите оба ключа нового приложения." :
          saved.configured ? "Для замены секрета оставьте Client ID пустым. Для смены приложения введите оба ключа." :
          "Введите ключи из одного приложения PayPal."}
      </p>
      <div className="paypal-row">
        <Button type="submit" size="sm" loading={busy === "save"} disabled={!canSave || !!busy}>
          Сохранить
        </Button>
        <Button type="button" size="sm" variant="default" loading={busy === "check"}
          disabled={!!busy || dirty || !saved.configured} leftSection={<Link2 size={16} />}
          onClick={() => void connect("check")}>Проверить подключение</Button>
        <a href="/finance/paypal">Открыть журнал PayPal</a>
      </div>
    </form>}
    {error && <Alert mt="md" color="red" role="alert">{error}</Alert>}
    {notice && <Alert mt="md" role="status">{notice}</Alert>}
  </section>;
}

type Range = { date_from: string; date_to: string };
type Row = {
  transaction_id: string;
  event_code: string;
  status: string;
  occurred_at: string;
  updated_at: string;
  currency: string;
  gross: string;
  fee: string;
  net: string;
  direction: "income" | "expense" | "zero";
  payer_name: string;
  payer_email: string;
  invoice_id: string;
  order_id?: string | null;
  order_number?: string | null;
  reference_id: string;
  subject: string;
};
type Total = { currency: string; income: string; expense: string; fee: string; net: string };
type Journal = {
  configured: boolean;
  environment: Environment;
  synced_at: string | null;
  error: string | null;
  complete: boolean;
  orders_unavailable?: boolean;
  items: Row[];
  total: number;
  currencies: string[];
  totals: Total[];
};

const PAGE_SIZE = 50;
const timeZone = "Asia/Seoul";
const seoulDay = new Intl.DateTimeFormat("sv-SE", { timeZone });
const seoulTime = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short", timeZone });
const stamp = (value: string) => seoulTime.format(new Date(value));
const amounts = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 8 });
// Pass decimal strings directly to Intl to preserve PayPal's full precision.
const money = (value: string) => amounts.format(value as `${number}`);
const net = (value: string) => (Number(value) > 0 ? "+" : "") + money(value);
const directions = { income: "Поступление", expense: "Расход", zero: "Без движения" };
const statuses: Record<string, string> = {
  S: "Завершена", P: "В ожидании", D: "Отклонена", V: "Отменена после проведения",
  F: "Частичный возврат", R: "В обработке",
};
// PayPal T-codes describe the event, not its direction on the account.
// https://developer.paypal.com/reports/reference/t-codes/
const events: Record<string, string> = {
  T0000: "Платёж", T0002: "Оплата подписки", T0003: "Регулярный платёж",
  T0005: "Оплата картой", T0006: "Оплата через Express Checkout",
  T0007: "Оплата на сайте", T0011: "Мобильный платёж",
  T0100: "Комиссия PayPal", T0106: "Комиссия за чарджбэк", T0107: "Комиссия за платёж",
  T0114: "Комиссия по спору", T0200: "Конвертация валюты", T0201: "Ручная конвертация",
  T0400: "Вывод на банковский счёт", T0401: "Автоматический вывод", T0403: "Вывод вручную",
  T1106: "Отмена платежа", T1107: "Возврат платежа", T1108: "Отмена комиссии",
  T1109: "Возврат комиссии", T1110: "Удержание по спору", T1111: "Снятие удержания по спору",
  T1201: "Чарджбэк", T1202: "Отмена чарджбэка", T1205: "Компенсация чарджбэка",
  T2107: "Удержание платежа", T2108: "Снятие удержания",
};
function statusLabel(row: Row) {
  if (row.event_code === "T1110") return "Удержано";
  if (row.event_code === "T1111") return "Снято";
  return statuses[row.status] || row.status;
}

function initialRange(): Range {
  const date_to = seoulDay.format(new Date());
  const first = new Date(date_to);
  first.setUTCDate(first.getUTCDate() - 29);
  return { date_from: first.toISOString().slice(0, 10), date_to };
}

function Summary({ totals }: { totals: Total[] }) {
  return <section aria-label="Итоги по валютам" className="surface paypal-summary">
    {totals.map(row => <dl key={row.currency}>
      <div><dt>Валюта</dt><dd>{row.currency}</dd></div>
      <div><dt>Поступления</dt><dd className="income">{money(row.income)}</dd></div>
      <div><dt>Расходы</dt><dd className="expense">{money(row.expense)}</dd></div>
      <div><dt>Комиссии</dt><dd>{money(row.fee)}</dd></div>
      <div><dt>Изменение баланса</dt><dd>{net(row.net)}</dd></div>
    </dl>)}
  </section>;
}

type LinkedOrder = { order_id: string; number: string };
type OpenOrder = (order: LinkedOrder) => void;

function OrderLink({ row, onOpen }: { row: Row; onOpen: OpenOrder }) {
  const id = orderUuid(row.order_id);
  const number = row.order_number?.trim();
  if (row.direction !== "income" || !id || !number) return null;
  return <div>
    <button type="button" className="oc-open" aria-haspopup="dialog"
      aria-label={"Открыть заказ 1С " + number}
      onClick={() => onOpen({ order_id: id, number })}>Заказ 1С {number}</button>
  </div>;
}

function Transactions({ rows, onOpen }: { rows: Row[]; onOpen: OpenOrder }) {
  return <div className="paypal-scroll">
    <table aria-label="Операции PayPal">
      <thead><tr>
        <th>Дата, Сеул</th><th>Операция</th><th>Транзакция</th><th>Контрагент</th>
        <th>Валюта</th><th>Сумма</th><th>Комиссия</th><th>Итого</th>
      </tr></thead>
      <tbody>{rows.map((row, i) => <tr key={row.transaction_id + "-" + i}>
        <td title={"Обновлено " + stamp(row.updated_at)}>{stamp(row.occurred_at)}</td>
        <td>
          <strong className={row.direction}>{directions[row.direction]}</strong>
          <small>{events[row.event_code]}</small>
          <small>{statusLabel(row)} · {row.event_code}</small>
          {row.subject && <small>{row.subject}</small>}
        </td>
        <td>{row.transaction_id}
          <OrderLink row={row} onOpen={onOpen} />
          {row.invoice_id && <small>Счёт {row.invoice_id}</small>}
          {row.reference_id && <small>Связано с {row.reference_id}</small>}
        </td>
        <td>{row.payer_name || row.payer_email || "—"}
          {row.payer_name && row.payer_email && <small>{row.payer_email}</small>}
        </td>
        <td>{row.currency}</td>
        <td>{money(row.gross)}</td>
        <td>{money(row.fee)}</td>
        <td><strong className={row.direction}>{net(row.net)}</strong></td>
      </tr>)}</tbody>
    </table>
  </div>;
}

function rangeError(range: Range) {
  if (!range.date_from || !range.date_to || range.date_from > range.date_to)
    return "Укажите даты начала и окончания в хронологическом порядке.";
  if (range.date_to > seoulDay.format(new Date()))
    return "Выберите период не позднее сегодняшнего дня по Сеулу.";
  if (Date.parse(range.date_to) - Date.parse(range.date_from) >= 31 * 86400000)
    return "PayPal загружает до 31 дня за один запрос. Сократите период.";
  return "";
}

export function PayPalJournal() {
  const cache = useQueryClient();
  const [range, setRange] = useState(initialRange);
  const [direction, setDirection] = useState("");
  const [currency, setCurrency] = useState("");
  const [search, setSearch] = useState("");
  const [q] = useDebouncedValue(search.trim(), 300);
  const [page, setPage] = useState(1);
  const [order, setOrder] = useState<LinkedOrder>();
  const invalid = rangeError(range);
  const params = new URLSearchParams({ ...range, page: String(page), page_size: String(PAGE_SIZE) });
  if (q) params.set("q", q);
  if (direction) params.set("direction", direction);
  if (currency) params.set("currency", currency);
  const query = useQuery({
    queryKey: [...journalKey, params.toString()],
    queryFn: () => api<Journal>("/api/paypal/journal?" + params),
    enabled: !invalid && q === search.trim(),
    retry: false,
    refetchInterval: 300_000,
  });
  const sync = useMutation({
    mutationFn: (dates: Range) => api<{ok: true; count: number}>("/api/paypal/sync", "POST", dates),
    onSettled: () => cache.invalidateQueries({ queryKey: journalKey }),
  });
  function changeDates(next: Range) {
    setRange(next);
    setPage(1);
    sync.reset();
  }
  function reset() {
    changeDates(initialRange());
    setDirection("");
    setCurrency("");
    setSearch("");
  }
  const loading = query.isPending || q !== search.trim();
  const data = !loading && !invalid ? query.data : undefined;
  const currencies = Array.from(new Set([currency, ...(query.data?.currencies ?? [])])).filter(Boolean);
  const offset = (page - 1) * PAGE_SIZE;
  const today = seoulDay.format(new Date());

  return <section className="paypal-journal">
    <div className="surface paypal-filters">
      <div className="paypal-row">
        <TextInput type="date" label="С" value={range.date_from} max={today} disabled={sync.isPending}
          onChange={e => changeDates({...range, date_from: e.currentTarget.value})} />
        <TextInput type="date" label="По" value={range.date_to} max={today} disabled={sync.isPending}
          onChange={e => changeDates({...range, date_to: e.currentTarget.value})} />
        <Button variant="light" leftSection={<RefreshCw size={15} />} loading={sync.isPending}
          disabled={!data?.configured || !!invalid} onClick={() => sync.mutate(range)}>
          {data?.complete ? "Обновить из PayPal" : "Загрузить из PayPal"}
        </Button>
        <Button component="a" href="/settings/paypal" variant="default" leftSection={<Settings size={15} />}>
          Настройки PayPal
        </Button>
      </div>
      <div className="paypal-row">
        <TextInput label="Поиск" type="search" value={search} maxLength={120} className="paypal-search"
          leftSection={<Search size={16} />} placeholder="Транзакция, счёт, имя, email или код"
          onChange={e => { setSearch(e.currentTarget.value); setPage(1); }} />
        <NativeSelect label="Направление" value={direction}
          data={[{value: "", label: "Все операции"}, {value: "income", label: "Поступления"},
            {value: "expense", label: "Расходы"}, {value: "zero", label: "Без движения"}]}
          onChange={e => { setDirection(e.currentTarget.value); setPage(1); }} />
        <NativeSelect label="Валюта" value={currency} data={[{ value: "", label: "Все" }, ...currencies]}
          onChange={e => { setCurrency(e.currentTarget.value); setPage(1); }} />
        <Button variant="subtle" color="gray" disabled={sync.isPending} onClick={reset}>Сбросить</Button>
      </div>
      <p className="paypal-hint">
        Период до 31 дня по Сеулу. Последние операции обновляются каждые 30 минут. PayPal может передавать их с задержкой до 3 часов.
      </p>
    </div>

    {invalid ? <Alert color="orange" role="alert">{invalid}</Alert> :
      loading ? <div className="loading"><Loader aria-label="Загрузка журнала" /></div> :
      query.error ? <Alert color="red" role="alert">{message(query.error)}
        <Button variant="subtle" onClick={() => void query.refetch()}>Повторить</Button></Alert> :
      !data?.configured ? <Alert color="orange" role="status">Для загрузки операций <a href="/settings/paypal">настройте подключение PayPal</a>.</Alert> :
      <>
        {data.environment === "sandbox" && <Alert color="orange">Открыта тестовая среда PayPal (Sandbox).</Alert>}
        {data.orders_unavailable && <Alert color="orange" role="status">
          Не удалось получить все номера заказов из 1С. Операции PayPal доступны.
        </Alert>}
        {(sync.error || data.error) && <Alert color="red" role="alert" title="Не удалось обновить операции PayPal">
          {sync.error ? message(sync.error) : data.error}
        </Alert>}
        {sync.isSuccess && <Alert role="status">Получено операций за выбранные даты · {sync.data.count}</Alert>}
        {!data.complete && <Alert color="orange" role="status">
          Период загружен не полностью. Нажмите «Загрузить из PayPal», чтобы получить все доступные операции.
        </Alert>}
        <div className="paypal-row paypal-count">
          <strong>Операций по фильтрам · {data.total}</strong>
          {data.synced_at && <span>Последнее обновление · {stamp(data.synced_at)} (Сеул)</span>}
        </div>
        {!!data.totals.length && <>
          <Summary totals={data.totals} />
          <p className="paypal-hint">В итогах учтены все движения баланса, включая удержания и конвертацию. Поступления и расходы показаны до комиссий.</p>
        </>}
        {(!!data.items.length || data.complete || page > 1) && <div className="surface paypal-results">
          {data.items.length ? <Transactions rows={data.items} onOpen={setOrder} /> :
            <p className="paypal-empty">По выбранным условиям операций нет.</p>}
          {(page > 1 || data.total > PAGE_SIZE) && <div className="paypal-row paypal-paging">
            <Button size="xs" variant="default" disabled={page === 1} onClick={() => setPage(page - 1)}>Назад</Button>
            <span>{data.items.length ? `${offset + 1}–${offset + data.items.length} из ${data.total}` : `Страница ${page}`}</span>
            <Button size="xs" variant="default" disabled={offset + PAGE_SIZE >= data.total} onClick={() => setPage(page + 1)}>Далее</Button>
          </div>}
        </div>}
      </>}
    {order && <DialogOrderDrawer order={order} backLabel="К журналу PayPal" onClose={() => setOrder(undefined)} />}
  </section>;
}
