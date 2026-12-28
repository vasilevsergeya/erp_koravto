import { useEffect, useState } from "react";
import { Modal } from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  ListTree,
  RefreshCw,
} from "lucide-react";
import { api } from "./api";
import "./proxy-history.css";

const sources = {
  public: "1С / внешний API",
  relay: "Старый API",
  ai: "AI · диалоги",
  bulk: "AI · более 10 артикулов",
  stock: "Сервис наличия",
  manual: "Ручная проверка",
  auto: "Автопроверка",
  service: "Служебный запрос",
};
const operations = {
  price: "Цена",
  stores: "Магазины",
  availability: "Наличие для AI",
  stock: "Число магазинов",
  check: "Проверка прокси",
};
const phases = {
  request: "Запрос",
  warmup: "Прогрев сессии",
  redirect: "Перенаправление",
  cache: "Из кэша",
  joined: "Объединён с другим",
  skipped: "Пропущен",
};
const results = {
  ok: "Успешно",
  empty: "Нет данных",
  blocked: "Доступ заблокирован",
  rate: "Лимит MOBIS",
  maintenance: "Технические работы",
  session: "Сессия истекла",
  response: "Ошибка ответа",
  connection: "Ошибка соединения",
  timeout: "Тайм-аут",
  interrupted: "Прервано",
  paused: "Пауза",
  unavailable: "Недоступно",
  auth: "Нужна авторизация",
  redirect: "Перенаправление",
};
const reasons: Record<string, string> = {
  black_y: "MOBIS вернул black=Y",
  http_status: "Ошибка HTTP",
  rate_limit: "Превышен лимит запросов",
  maintenance: "Сервис на обслуживании",
  session_expired: "Сессия MOBIS истекла",
  invalid_response: "Не удалось разобрать ответ",
  timeout: "Истекло время ожидания",
  transport_error: "Сбой соединения с MOBIS",
  cancelled: "Запрос отменён",
  no_proxies: "Нет доступных прокси",
  prior_denial: "Ранее получен отказ по артикулу",
  paused: "Отправка запросов приостановлена",
  proxy_unavailable: "Прокси недоступен",
  attempts_exhausted: "Исчерпаны попытки",
  no_match: "Артикул не найден",
  no_price: "Цена не указана",
  no_stores: "Магазины не найдены",
  unexpected_error: "Непредвиденная ошибка",
  retry_after: "MOBIS запросил паузу",
};

type EventRow = {
  id: number;
  request_id: string;
  source: keyof typeof sources;
  part_number: string;
  brand: string | null;
  operation: keyof typeof operations;
  phase: keyof typeof phases;
  proxy_id: number | null;
  page: number;
  attempt: number;
  http_status: number | null;
  result: keyof typeof results;
  reason: string | null;
  started_at: number;
  finished_at: number;
  duration_ms: number;
};
type Page = { items: EventRow[]; next_before: number | null; dropped: number };
type Query = { filters: string; cursors: number[] };

const moscow = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Europe/Moscow",
  day: "2-digit",
  month: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
const stamp = (seconds: number) => moscow.format(seconds * 1000);

function HistoryRow({
  row,
  onChain,
}: {
  row: EventRow;
  onChain?: (id: string) => void;
}) {
  const local = ["cache", "joined", "skipped"].includes(row.phase);
  const failed = !["ok", "empty", "redirect"].includes(row.result);
  return (
    <tr>
      <td>
        <time>
          <span>Запрос </span>
          {stamp(row.started_at)}
        </time>
        <small>
          <span>Завершение </span>
          {stamp(row.finished_at)}
        </small>
      </td>
      <td>
        <b>{row.part_number || "—"}</b>
        <small>{row.brand || "—"}</small>
      </td>
      <td>
        {sources[row.source]}
        <small>{operations[row.operation]}</small>
      </td>
      <td>
        {row.proxy_id ? "Прокси №" + row.proxy_id : "Без прокси"}
        <small>{row.duration_ms.toLocaleString("ru-RU")} мс</small>
      </td>
      <td>
        {phases[row.phase]}
        <small>
          {local
            ? "Без отправки HTTP"
            : "Стр. " + row.page + " · попытка " + row.attempt}
        </small>
      </td>
      <td>
        <strong className={failed ? "ph-failure" : "ph-success"}>
          {results[row.result]}
        </strong>
        <small>
          {row.http_status ? "HTTP " + row.http_status : !local && "Без ответа"}
          {row.reason && (
            <>
              {(!local || row.http_status) && " · "}
              {reasons[row.reason] || row.reason}
            </>
          )}
        </small>
      </td>
      {onChain && (
        <td>
          <button
            type="button"
            className="ph-link"
            onClick={() => onChain(row.request_id)}
            title={"Все события запроса " + row.request_id}
            aria-label={"Цепочка запроса " + row.request_id}
          >
            <ListTree size={15} /> Цепочка
          </button>
        </td>
      )}
    </tr>
  );
}

function choices(labels: Record<string, string>) {
  return Object.entries(labels).map(([value, label]) => (
    <option key={value} value={value}>
      {label}
    </option>
  ));
}

export function ProxyHistory({
  proxy,
  onClose,
}: {
  proxy: number;
  onClose: () => void;
}) {
  const mobile = useMediaQuery("(max-width: 760px)");
  const [query, setQuery] = useState<Query>({
    filters: proxy ? "proxy_id=" + proxy : "",
    cursors: [],
  });
  const [chain, setChain] = useState<{ id: string; previous: Query } | null>(
    null,
  );
  const [data, setData] = useState<Page>();
  const [error, setError] = useState("");
  const [validation, setValidation] = useState("");

  useEffect(() => {
    let current = true;
    setError("");
    setData(undefined);
    const params = new URLSearchParams(query.filters);
    const cursor = query.cursors.at(-1);
    if (cursor) params.set("before", String(cursor));
    params.set("limit", "50");
    api<Page>("/api/admin/proxies/history?" + params)
      .then((result) => {
        if (current) setData(result);
      })
      .catch(() => {
        if (current)
          setError("Не удалось загрузить историю запросов. Повторите попытку.");
      });
    return () => {
      current = false;
    };
  }, [query]);

  function openChain(id: string) {
    setChain({ id, previous: query });
    setQuery({ filters: "request_id=" + id, cursors: [] });
  }
  function apply(form: HTMLFormElement) {
    const params = new URLSearchParams();
    for (const [k, v] of new FormData(form)) {
      const field = String(v).trim();
      if (!field) continue;
      if (k === "since" || k === "until") {
        // Both limits refer to minutes shown in Moscow time.
        const ts = Date.parse(
          field + (k === "until" ? ":59.999" : ":00") + "+03:00",
        );
        params.set(k, String(ts / 1000));
      } else if (
        k === "part_number" &&
        !/^[a-zA-Z0-9]+$/.test(field.replace(/[\s\-‐‑‒–—−]+/g, ""))
      ) {
        setValidation(
          "Для поиска по артикулу используйте латинские буквы и цифры. Допустимы дефисы и пробелы.",
        );
        return;
      } else {
        params.set(k, field);
      }
    }
    if (
      params.has("since") &&
      params.has("until") &&
      Number(params.get("since")) > Number(params.get("until"))
    ) {
      setValidation("Начало периода должно быть раньше окончания.");
      return;
    }
    setValidation("");
    setQuery({ filters: params.toString(), cursors: [] });
  }

  return (
    <Modal
      opened
      onClose={onClose}
      fullScreen={mobile}
      size="min(96vw, 1260px)"
      centered
      zIndex={1200}
      closeButtonProps={{ "aria-label": "Закрыть историю" }}
      title={<strong>История запросов к MOBIS</strong>}
    >
      <section className="proxy-history" aria-label="История MOBIS">
        <p>
          Время по Москве · Сначала новые · Хранение до 30 дней или 200 000
          событий
        </p>
        <form
          hidden={!!chain}
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            apply(e.currentTarget);
          }}
        >
          <label>
            Артикул
            <input
              name="part_number"
              maxLength={128}
              placeholder="Номер или часть"
            />
          </label>
          <label>
            Прокси
            <select name="proxy_id" defaultValue={proxy || ""}>
              <option value="">Все прокси</option>
              {Array.from({ length: 20 }, (_, i) => (
                <option key={i} value={i + 1}>
                  №{i + 1}
                </option>
              ))}
            </select>
          </label>
          <label>
            Источник
            <select name="source">
              <option value="">Все источники</option>
              {choices(sources)}
            </select>
          </label>
          <label>
            Результат
            <select name="result">
              <option value="">Все результаты</option>
              <option value="error">Все ошибки</option>
              {choices(results)}
            </select>
          </label>
          <label>
            Операция
            <select name="operation">
              <option value="">Все операции</option>
              {choices(operations)}
            </select>
          </label>
          <label>
            Этап
            <select name="phase">
              <option value="">Все этапы</option>
              <option value="http">Все HTTP-запросы</option>
              {choices(phases)}
            </select>
          </label>
          <label>
            С (МСК)
            <input type="datetime-local" name="since" />
          </label>
          <label>
            По (МСК)
            <input type="datetime-local" name="until" />
          </label>
          <div className="ph-controls">
            <button type="submit" className="ph-apply">
              Показать
            </button>
            <button
              type="button"
              onClick={(event) => {
                const form = event.currentTarget.form!;
                form.reset();
                (
                  form.elements.namedItem("proxy_id") as HTMLSelectElement
                ).value = "";
                apply(form);
              }}
            >
              Сбросить
            </button>
          </div>
          {validation && <div role="alert">{validation}</div>}
        </form>
        {chain && (
          <div className="ph-chain">
            <button
              type="button"
              onClick={() => {
                setQuery(chain.previous);
                setChain(null);
              }}
            >
              <ArrowLeft size={15} /> К списку
            </button>
            <b>Цепочка запроса {chain.id}</b>
          </div>
        )}
        {data && data.dropped > 0 && (
          <div className="pa-warn" role="status">
            Пропущено событий с запуска сервиса — {data.dropped}.
          </div>
        )}
        <div className="ph-nav">
          <button
            type="button"
            onClick={() => setQuery({ ...query, cursors: [] })}
          >
            <RefreshCw size={14} /> Обновить
          </button>
          <span role="status" aria-live="polite">
            {data
              ? "Стр. " + (query.cursors.length + 1)
              : !error && "Загрузка…"}
          </span>
          <button
            type="button"
            aria-label="Новее"
            disabled={!query.cursors.length}
            onClick={() =>
              setQuery({ ...query, cursors: query.cursors.slice(0, -1) })
            }
          >
            <ChevronLeft size={16} /> <span>Новее</span>
          </button>
          <button
            type="button"
            aria-label="Старее"
            disabled={!data?.next_before}
            onClick={() => {
              if (data?.next_before)
                setQuery({
                  ...query,
                  cursors: [...query.cursors, data.next_before],
                });
            }}
          >
            <span>Старее</span> <ChevronRight size={16} />
          </button>
        </div>
        {error && (
          <div className="pa-warn" role="alert">
            {error}
          </div>
        )}
        {data &&
          (!data.items.length ? (
            <p role="status">Запросов по выбранным условиям нет.</p>
          ) : (
            <div className="ph-scroll">
              <table aria-label="События MOBIS">
                <thead>
                  <tr>
                    <th>Запрос / завершение</th>
                    <th>Артикул / марка</th>
                    <th>Источник / операция</th>
                    <th>Прокси / время</th>
                    <th>Этап</th>
                    <th>Результат</th>
                    {!chain && <th>Подробности</th>}
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((row) => (
                    <HistoryRow
                      key={row.id}
                      row={row}
                      onChain={chain ? undefined : openChain}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          ))}
      </section>
    </Modal>
  );
}
