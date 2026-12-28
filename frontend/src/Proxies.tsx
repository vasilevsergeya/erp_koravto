import { useEffect, useRef, useState } from "react";
import { Modal, TextInput, PasswordInput, Button, Switch } from "@mantine/core";
import { Activity, History, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { api, ApiError } from "./api";
import { ProxyHistory } from "./ProxyHistory";
import "./proxies.css";
type Row = {
  id: number;
  revision: number;
  name: string;
  endpoint: string;
  username: string;
  has_password: boolean;
  reason: string;
  blocked?: boolean;
  since: number | null;
  retry_at: number | null;
  last: string | null;
  last_at: number | null;
  checked_at: number | null;
  health: string | null;
  check_detail?: string | null;
  check_ms: number | null;
  failures: number;
  total: number;
  ok: number;
  failed: number;
  interrupted: number;
  average_ms: number | null;
  samples: number;
  per_minute: number;
  busy: boolean;
};
type Dispatcher = {
  queued: { onec: number; ai: number; bulk: number; service: number };
  active: number;
  http_last_minute: number;
  cache_hits: number;
  joined: number;
  paused: boolean;
  manual_check_allowed?: boolean;
  reason: string;
  paused_at: number | null;
  retry_at: number | null;
  interval: number;
};
type Draft = {
  draft_id: string;
  conversation_id: string;
  number: string | null;
  total: number;
  completed: number;
  pending: number;
  state: "running" | "waiting" | "paused";
  updated_at: number;
  resume_at: number | null;
};
type Limits = {
  revision: number;
  max_concurrent: number;
  global_interval_seconds: number;
  proxy_interval_seconds: number;
};
type Data = {
  proxies: Row[];
  capacity: number;
  pending: number;
  dispatcher?: Dispatcher;
  limits?: Limits;
  drafts?: Draft[] | null;
};
type Form = Pick<
  Row,
  "id" | "revision" | "name" | "endpoint" | "username" | "has_password"
> & { password: string; clear: boolean };
type RowAction = "check" | "reset-counters" | "enable" | "disable" | "delete";
const base = "/api/admin/proxies";
const label: Record<string, string> = {
  ok: "Ответ получен",
  blocked: "Доступ ограничен",
  rate: "Лимит MOBIS",
  mass_errors: "Ошибки на нескольких прокси",
  session: "Сессия истекла",
  response: "Ошибка ответа",
  maintenance: "Сервис недоступен",
  connection: "Ошибка соединения",
  timeout: "Тайм-аут",
  interrupted: "Прервано",
  manual: "Выключен вручную",
  slow: "3 медленных ответа из 5",
  three_failures: "3 ошибки подряд",
  five_failures: "5 ошибок подряд",
};
const time = (x: number | null) =>
  x
    ? new Date(x * 1000).toLocaleString("ru-RU", {
        day: "2-digit",
        month: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      })
    : "—";
const duration = (ms: number | null) =>
  ms === null
    ? "—"
    : (ms / 1000).toLocaleString("ru-RU", { maximumFractionDigits: 2 }) + " с";
function msg(e: unknown) {
  return e instanceof Error ? e.message : "Не удалось выполнить запрос";
}

function canCheck(status?: Dispatcher) {
  return status?.manual_check_allowed ?? !status?.paused;
}

function isBlocked(row: Row) {
  return row.reason === "blocked" || row.blocked === true;
}

function inRotation(row: Row) {
  return !row.reason && !isBlocked(row);
}

function checkLabel(row: Row) {
  if (row.check_detail === "no_match") return "Контрольный артикул не найден";
  if (row.check_detail === "no_price") return "Нет цены контрольного артикула";
  return label[row.health ?? ""] ?? "Ошибка";
}

function checkedRow(before: Row, result: Data) {
  const row = result.proxies.find((item) => item.id === before.id);
  // The check itself can change the revision when it disables or restores a proxy.
  if (
    !row ||
    row.endpoint !== before.endpoint ||
    !row.checked_at ||
    row.checked_at <= (before.checked_at ?? 0)
  )
    return null;
  return row;
}

function checkDetail(before: Row, result: Data) {
  const row = checkedRow(before, result);
  if (!row?.health || row.health === "interrupted")
    return "Нет нового результата";
  if (row.health === "ok") {
    if (isBlocked(before) && inRotation(row))
      return "Проверка пройдена, прокси возвращён в ротацию";
    if (row.reason === "manual")
      return "Проверка пройдена, прокси остаётся выключенным вручную";
  }
  return checkLabel(row);
}

function runAction(row: Row, action: RowAction) {
  return api<Data>(base + "/" + row.id + "/" + action, "POST", {
    revision: row.revision,
  });
}

// A manual check or poll started before a save can finish after the PUT.
function latestLimits(previous?: Limits, incoming?: Limits) {
  return previous && (!incoming || previous.revision > incoming.revision)
    ? previous
    : incoming;
}

function limitInputs(limits: Limits) {
  return {
    revision: limits.revision,
    max_concurrent: String(limits.max_concurrent),
    global_interval_seconds: limits.global_interval_seconds.toLocaleString("ru-RU"),
    proxy_interval_seconds: limits.proxy_interval_seconds.toLocaleString("ru-RU"),
  };
}

const limitFields = [
  { key: "max_concurrent", label: "Количество потоков", hint: "1–20 запросов одновременно", min: 1, max: 20 },
  { key: "global_interval_seconds", label: "Общая пауза, с", hint: "0,25–10 с между стартами", min: 0.25, max: 10 },
  { key: "proxy_interval_seconds", label: "Пауза на каждом прокси, с", hint: "1–10 с после ответа", min: 1, max: 10 },
] as const;

function RequestLimits({
  limits,
  onSaved,
  refresh,
}: {
  limits: Limits;
  onSaved: (next: Limits) => void;
  refresh: () => void;
}) {
  // Only edits keep a private copy. Background refreshes update the live values.
  const [draft, setDraft] = useState<ReturnType<typeof limitInputs>>();
  const [saving, setSaving] = useState(false);
  const [savedRevision, setSavedRevision] = useState<number>();
  const [error, setError] = useState("");
  const values = draft ?? limitInputs(limits);
  const stale = values.revision !== limits.revision;
  const parse = (s: string) => Number(s.trim().replace(",", "."));
  const invalid = limitFields.filter(({ key, min, max }) => {
    const raw = values[key].trim();
    const pattern = key === "max_concurrent" ? /^\d+$/ : /^\d+(?:[.,]\d{1,2})?$/;
    return !pattern.test(raw) || parse(raw) < min || parse(raw) > max;
  });
  const changed = limitFields.some(({ key }) => parse(values[key]) !== limits[key]);
  const canSave = changed && !saving && !stale && !invalid.length;
  async function save() {
    if (!canSave) return;
    setSaving(true);
    setError("");
    try {
      const next = await api<Limits>(base + "/limits", "PUT", {
        revision: values.revision,
        max_concurrent: parse(values.max_concurrent),
        global_interval_seconds: parse(values.global_interval_seconds),
        proxy_interval_seconds: parse(values.proxy_interval_seconds),
      });
      onSaved(next);
      setDraft(undefined);
      setSavedRevision(next.revision);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setError("Настройки изменились. Обновите данные и проверьте значения.");
        refresh();
      } else {
        setError(msg(e));
      }
    } finally {
      setSaving(false);
    }
  }
  return (
    <form
      className="pa-limits"
      aria-label="Настройки запросов"
      autoComplete="off"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <div className="pa-limits-heading">
        <strong>Настройки запросов</strong>
        <span>Для всех запросов к MOBIS из 1С, диалогов, внешнего API и служебных проверок</span>
      </div>
      <div className="pa-limits-fields">
        {limitFields.map(({ key, label, hint }) => (
          <TextInput
            key={key}
            label={label}
            description={hint}
            inputMode={key === "max_concurrent" ? "numeric" : "decimal"}
            size="xs"
            value={values[key]}
            disabled={saving}
            error={invalid.some((field) => field.key === key)}
            onChange={(e) => {
              setDraft({ ...values, [key]: e.currentTarget.value });
              setError("");
              setSavedRevision(undefined);
            }}
          />
        ))}
        <div className="pa-limits-actions">
          <Button type="submit" size="xs" color="teal.9" loading={saving} disabled={!canSave}>
            Сохранить настройки
          </Button>
          {draft && (
            <Button
              type="button"
              size="xs"
              variant="subtle"
              color="gray.8"
              disabled={saving}
              onClick={() => {
                setDraft(undefined);
                setError("");
              }}
            >
              {stale ? "Принять текущие" : "Отменить"}
            </Button>
          )}
        </div>
      </div>
      {stale && !saving ? (
        <div role="alert" className="pa-warn">
          Настройки изменены другим администратором. Сейчас действует лимит{" "}
          {limits.max_concurrent}, общая пауза {limits.global_interval_seconds.toLocaleString("ru-RU")} с,
          на прокси {limits.proxy_interval_seconds.toLocaleString("ru-RU")} с. Примите текущие значения перед правкой.
        </div>
      ) : error ? (
        <div role="alert" className="pa-warn">{error}</div>
      ) : invalid.length ? (
        <div role="alert" className="pa-warn">
          Проверьте диапазоны. Число потоков должно быть целым, паузы можно указать с точностью до сотых секунды.
        </div>
      ) : savedRevision === limits.revision ? (
        <div role="status">Настройки запросов сохранены. Защитные паузы и блокировки сохраняются.</div>
      ) : null}
    </form>
  );
}

function Monitor({
  status,
  limits,
  drafts,
  resume,
  resuming,
  checking,
}: {
  status: Dispatcher;
  limits?: Limits;
  drafts: Data["drafts"];
  resume: (at: number) => void;
  resuming: boolean;
  checking: boolean;
}) {
  const { queued, paused, reason, paused_at, retry_at } = status;
  return (
    <section className="pa-monitor" aria-label="Диспетчер MOBIS">
      {paused && (
        <div className="pa-pause" role="status">
          <div>
            <strong>Рабочие запросы и автопроверки MOBIS приостановлены</strong>
            <div>
              {reason === "blocked"
                ? "Общее ограничение доступа"
                : (label[reason] ?? "Пауза")}{" "}
              · с {time(paused_at)}
              {retry_at && (
                <>
                  {" "}
                  ·{" "}
                  {reason === "blocked"
                    ? "Подтверждение доступно с"
                    : "Следующая попытка"}{" "}
                  {time(retry_at)}
                </>
              )}
            </div>
            {canCheck(status) && (
              <div>
                Ручная проверка не снимает паузу. После успешной проверки
                заблокированный прокси вернётся в ротацию, если он не выключен
                вручную.
              </div>
            )}
          </div>
          {reason === "blocked" && paused_at !== null && !retry_at && (
            <Button
              size="xs"
              color="orange.9"
              loading={resuming}
              disabled={checking}
              onClick={() => resume(paused_at)}
            >
              Подтвердить восстановление доступа
            </Button>
          )}
        </div>
      )}
      <div className="pa-metrics">
        <div>
          <b>Запросы к MOBIS</b>
          <span>
            <strong>{status.http_last_minute}</strong> за 60 с
          </span>
          <span>Интервал от {(limits?.global_interval_seconds ?? status.interval).toLocaleString("ru-RU")} с</span>
        </div>
        <div>
          <b>В очереди · выполняется {status.active}{limits && ` из ${limits.max_concurrent}`}</b>
          <span>
            1С и другие внешние <strong>{queued.onec}</strong>
          </span>
          <span>
            AI <strong>{queued.ai}</strong>
          </span>
          <span>
            Массовые AI <strong>{queued.bulk}</strong>
          </span>
          <span>
            Служебные <strong>{queued.service}</strong>
          </span>
        </div>
        <div title="Операция — проверка цены одной марки или страницы наличия.">
          <b>Сэкономлено операций с запуска</b>
          <span>
            Из кэша <strong>{status.cache_hits}</strong>
          </span>
          <span>
            Объединено <strong>{status.joined}</strong>
          </span>
        </div>
      </div>
      {drafts == null ? (
        <div className="pa-warn">
          Данные о прогрессе диалогов временно недоступны
        </div>
      ) : drafts.length === 0 ? (
        <div className="pa-idle">Нет незавершённых проверок в диалогах</div>
      ) : (
        <ul className="pa-drafts" aria-label="Проверка артикулов в диалогах">
          {drafts.map((d) => (
            <li key={d.draft_id}>
              <a
                href={"/?conversation=" + encodeURIComponent(d.conversation_id)}
                target="_blank"
                rel="noopener noreferrer"
              >
                Диалог {d.number || d.conversation_id.slice(0, 8)}
              </a>
              <span>
                <progress
                  aria-label="Проверено артикулов"
                  value={d.completed}
                  max={d.total || 1}
                />
                {d.completed} из {d.total}
              </span>
              <b>Осталось {d.pending}</b>
              <span>
                {d.state === "running"
                  ? "Проверка"
                  : d.state === "paused"
                    ? "Пауза"
                    : "В очереди"}
              </span>
              <small>
                Обновлено {time(d.updated_at)}
                {d.resume_at && <> · Проверка очереди с {time(d.resume_at)}</>}
              </small>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function Proxies() {
  const [historyProxy, setHistoryProxy] = useState<number | null>(null);
  const [data, setData] = useState<Data>(),
    [error, setError] = useState(""),
    [note, setNote] = useState(""),
    [filter, setFilter] = useState("all");
  const [form, setForm] = useState<Form | null>(null),
    [formError, setFormError] = useState(""),
    [saving, setSaving] = useState(false),
    [busy, setBusy] = useState<Record<number, RowAction>>({});
  const [batch, setBatch] = useState<{
      id: number;
      position: number;
      total: number;
    } | null>(null),
    [resuming, setResuming] = useState(false);
  const generation = useRef(0),
    mounted = useRef(true),
    stopChecks = useRef(false);
  async function refresh() {
    const stamp = ++generation.current;
    try {
      const v = await api<Data>(base);
      if (stamp === generation.current) {
        if (!canCheck(v.dispatcher)) stopChecks.current = true;
        setData((prev) => ({ ...v, limits: latestLimits(prev?.limits, v.limits) }));
        setError("");
        return v;
      }
    } catch (e) {
      if (stamp === generation.current) {
        stopChecks.current = true;
        setError(msg(e));
      }
    }
  }
  useEffect(() => {
    mounted.current = true;
    void refresh();
    const id = setInterval(() => {
      if (!document.hidden) void refresh();
    }, 7000);
    return () => {
      mounted.current = false;
      clearInterval(id);
      generation.current++;
    };
  }, []);
  const rows = data?.proxies ?? [],
    active = rows.filter(inRotation).length,
    paused = data?.dispatcher?.paused,
    checksDisabled =
      !canCheck(data?.dispatcher) || !!error || !!batch || resuming,
    batchDisabled =
      checksDisabled || !rows.length || Object.keys(busy).length > 0;
  const visible = rows.filter((r) => {
    if (filter === "on") return inRotation(r);
    if (filter === "off") return !inRotation(r);
    if (filter === "blocked") return isBlocked(r);
    if (filter === "bad") return r.failures > 0 || isBlocked(r);
    return true;
  });
  function edit(r?: Row) {
    setFormError("");
    setForm({
      id: r?.id ?? 0,
      revision: r?.revision ?? 0,
      name: r?.name ?? "",
      endpoint: r?.endpoint ?? "",
      username: r?.username ?? "",
      has_password: r?.has_password ?? false,
      password: "",
      clear: false,
    });
  }
  async function save() {
    if (!form) return;
    setSaving(true);
    setFormError("");
    try {
      const { id, revision, name, endpoint, username, password, clear } = form;
      await api<Data>(id ? base + "/" + id : base, id ? "PUT" : "POST", {
        revision,
        name,
        endpoint,
        username,
        password: clear ? "" : password || null,
      });
      setForm(null);
      setNote("Настройки сохранены");
      await refresh();
    } catch (e) {
      setFormError(msg(e));
    } finally {
      setSaving(false);
    }
  }
  async function act(r: Row, action: RowAction) {
    if (batch || busy[r.id] || (r.busy && action !== "disable")) return;
    if (action === "check" && checksDisabled) return;
    if (action === "enable" && isBlocked(r)) return;
    if (
      action === "delete" &&
      !confirm("Удалить «" + r.name + "» из списка прокси?")
    )
      return;
    if (
      action === "reset-counters" &&
      !confirm(
        "Сбросить счетчики для «" +
          r.name +
          "» (№" +
          r.id +
          ")? Будут обнулены попытки, ошибки и статистика времени ответа. Последний ответ, блокировки и настройки ротации сохранятся.",
      )
    )
      return;
    setBusy((b) => ({ ...b, [r.id]: action }));
    try {
      const result = await runAction(r, action);
      if (!mounted.current) return;
      // Parallel responses can include old snapshots of all the other rows.
      // Merge just the affected row until the next authoritative refresh.
      const updated = result.proxies.find((item) => item.id === r.id);
      ++generation.current;
      setData((prev) => {
        if (!prev) return prev;
        return {
          ...prev,
          dispatcher: canCheck(result.dispatcher)
            ? prev.dispatcher
            : result.dispatcher,
          proxies: prev.proxies.map((row) =>
            updated &&
            row.id === r.id &&
            row.endpoint === updated.endpoint &&
            row.revision <= updated.revision &&
            (row.last_at ?? 0) <= (updated.last_at ?? 0)
              ? updated
              : row,
          ),
        };
      });
      const detail =
        action === "check"
          ? checkDetail(r, result)
          : action === "reset-counters"
            ? "Счётчики сброшены"
            : action === "delete"
              ? "Прокси удалён"
              : "Настройки обновлены";
      setNote(r.name + " · " + detail);
    } catch (e) {
      setNote(r.name + " · " + msg(e));
    } finally {
      if (mounted.current) {
        setBusy((b) => {
          const next = { ...b };
          delete next[r.id];
          return next;
        });
        void refresh();
      }
    }
  }
  async function checkAll() {
    if (!data || batchDisabled) return;
    const targets = rows;
    let current = data;
    let ok = 0,
      denied = 0,
      failed = 0,
      restored = 0;
    stopChecks.current = false;
    setNote("");
    // Keep the original set and revisions. Never retry a slot or follow an edited address.
    for (const [index, target] of targets.entries()) {
      if (
        !mounted.current ||
        stopChecks.current ||
        !canCheck(current.dispatcher)
      )
        break;
      const row = current.proxies.find((item) => item.id === target.id);
      if (
        !row ||
        row.busy ||
        row.revision !== target.revision ||
        row.endpoint !== target.endpoint
      )
        continue;
      setBatch({ id: row.id, position: index + 1, total: targets.length });
      try {
        const result = await runAction(row, "check");
        if (!mounted.current) return;
        const checked = checkedRow(row, result);
        const health = checked?.health;
        ++generation.current;
        current = result;
        setData((prev) => ({
          ...result,
          drafts: prev?.drafts,
          limits: latestLimits(prev?.limits, result.limits),
        }));
        if (health === "ok" && checked) {
          ok++;
          if (isBlocked(row) && inRotation(checked)) restored++;
        } else if (health === "blocked" || health === "rate") denied++;
        else if (health && health !== "interrupted") failed++;
        if (health === "rate" || health === "maintenance") break;
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 409)) {
          failed++;
          break;
        }
        // A busy or changed proxy is skipped. A global restriction stops the run.
        const refreshed = await refresh();
        if (!refreshed) break;
        current = refreshed;
      }
    }
    if (!mounted.current) return;
    const skipped = targets.length - ok - denied - failed;
    setNote(
      `Прокси ${targets.length} · Успешно ${ok} · Отказы MOBIS ${denied} · Ошибки ${failed} · Пропущено ${skipped} · Возвращено в ротацию ${restored}`,
    );
    await refresh();
    setBatch(null);
  }
  async function resume(paused_at: number) {
    if (
      !confirm(
        "MOBIS подтвердил восстановление доступа? Возобновятся рабочие запросы и автопроверки. Заблокированные прокси вернутся в ротацию только после успешной проверки. Выключенные вручную останутся выключенными.",
      )
    )
      return;
    setResuming(true);
    try {
      await api(base + "/resume", "POST", { paused_at, confirmed: true });
      setNote("");
    } catch (e) {
      setNote(msg(e));
    } finally {
      await refresh();
      setResuming(false);
    }
  }
  return (
    <section className="proxy-admin">
      <div className="pa-tools">
        <div>
          <strong>MOBIS</strong>
          <span>
            В ротации{" "}
            <b>
              {active} из {rows.length}
            </b>
          </span>
          <span>
            Занято <b>{rows.filter((p) => p.busy).length}</b>
          </span>
          <span>
            Попыток за минуту{" "}
            <b>{rows.reduce((n, r) => n + r.per_minute, 0)}</b>
          </span>
        </div>
        <div>
          <select
            aria-label="Состояние прокси"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          >
            <option value="all">Все прокси</option>
            <option value="on">В ротации</option>
            <option value="off">Отключены</option>
            <option value="blocked">
              Заблокированы ({rows.filter(isBlocked).length})
            </option>
            <option value="bad">С ошибками</option>
          </select>
          <button
            type="button"
            title="Обновить"
            aria-label="Обновить"
            onClick={() => void refresh()}
          >
            <RefreshCw size={15} />
          </button>
          <button type="button" onClick={() => setHistoryProxy(0)}>
            <History size={15} />
            История запросов
          </button>
          <button disabled={batchDisabled} onClick={() => void checkAll()}>
            <Activity size={15} />
            {batch
              ? "Проверяем " + batch.position + " / " + batch.total
              : "Проверить все"}
          </button>
          <button
            className="pa-add"
            title={
              rows.length === data?.capacity
                ? "Все 20 мест заняты. Измените существующую запись."
                : "Добавить прокси"
            }
            disabled={!data || !!batch || rows.length >= data.capacity}
            onClick={() => edit()}
          >
            <Plus size={15} />
            Добавить
          </button>
        </div>
      </div>
      {data?.dispatcher && (
        <Monitor
          status={data.dispatcher}
          limits={data.limits}
          drafts={data.drafts}
          resume={resume}
          resuming={resuming}
          checking={!!batch || Object.values(busy).includes("check")}
        />
      )}
      {data?.limits && (
        <RequestLimits
          limits={data.limits}
          onSaved={(next) =>
            setData((prev) => prev && { ...prev, limits: latestLimits(prev.limits, next) })
          }
          refresh={() => void refresh()}
        />
      )}
      <div className="pa-info">
        {data?.limits && `Интервал ${data.limits.proxy_interval_seconds.toLocaleString("ru-RU")} с на прокси · `}
        Одна ручная проверка на адрес ·{" "}
        {!canCheck(data?.dispatcher)
          ? "Ручные проверки приостановлены"
          : paused
            ? "Ручные проверки доступны"
            : "Автопроверка отключённых каждые 30 мин"}
        <details>
          <summary>Правила ротации</summary>Если MOBIS блокирует один прокси при
          проверке или рабочем запросе, ERP сразу исключает только этот адрес.
          Очередь продолжает работу. ERP не повторяет отклонённый запрос. Общие
          ограничения MOBIS приостанавливают всю очередь. Прокси вернётся в
          ротацию, только когда ручная или плановая проверка получит цену
          контрольного артикула 58310G7A30. Автопроверка через 30 минут при
          доступном MOBIS. Изменение настроек не снимает блокировку. При
          технических сбоях допускается до 5 неудачных попыток на рабочий
          запрос. Отключение после 3 ошибок подряд или 3 ответов от 6 с среди
          последних 5. Для возврата медленного прокси нужен успешный ответ
          быстрее 4 с. Выключенные вручную остаются вне ротации. При отключении
          уходит письмо администратору.
        </details>
      </div>
      {data?.pending ? (
        <div className="pa-warn">
          Ожидают отправки уведомлений — {data.pending}
        </div>
      ) : null}
      {error && (
        <div className="pa-warn" role="alert">
          {error} Данные могут быть устаревшими.
        </div>
      )}
      {note && <div role="status">{note}</div>}
      <div className="pa-scroll">
        <table>
          <thead>
            <tr>
              {[
                "№",
                "Ротация",
                "Название и адрес",
                "Последний ответ MOBIS",
                "Среднее время",
                "Нагрузка",
                "Попытки",
                "Причина отключения",
                "Действия",
              ].map((h) => (
                <th key={h}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visible.map((r) => {
              const wait = !!busy[r.id] || !!batch,
                checking = busy[r.id] === "check" || batch?.id === r.id,
                blocked = isBlocked(r),
                active = inRotation(r),
                hint = blocked
                  ? r.reason === "manual"
                    ? "После успешной проверки прокси можно включить вручную"
                    : "Прокси автоматически вернётся в ротацию после успешной проверки"
                  : undefined,
                checkedLast =
                  r.checked_at &&
                  (!r.last_at || r.checked_at >= r.last_at - 0.1),
                result = checkedLast ? r.health : r.last;
              return (
                <tr key={r.id} className={!active ? "pa-off" : ""}>
                  <td>{r.id}</td>
                  <td title={hint}>
                    <Switch
                      color="teal"
                      size="sm"
                      checked={active}
                      disabled={blocked || wait || (paused && !active)}
                      aria-label={"Ротация " + r.name}
                      onChange={() => act(r, active ? "disable" : "enable")}
                    />
                    <small>
                      {!active ? "Выкл." : r.busy ? "Занят" : "Вкл."}
                    </small>
                  </td>
                  <td>
                    <b>{r.name}</b>
                    <small>{r.endpoint}</small>
                  </td>
                  <td>
                    <span
                      className={
                        "pa-health " +
                        (result === "ok" ? "good" : result ? "bad" : "")
                      }
                    >
                      {result
                        ? checkedLast
                          ? checkLabel(r)
                          : label[result]
                        : "Нет данных"}
                    </span>
                    <small>
                      {time(Math.max(r.checked_at ?? 0, r.last_at ?? 0))}
                    </small>
                  </td>
                  <td title={"По последним " + r.samples + " попыткам"}>
                    <b className={(r.average_ms ?? 0) >= 6000 ? "bad" : ""}>
                      {duration(r.average_ms)}
                    </b>
                    <small>Проверка {duration(r.check_ms)}</small>
                  </td>
                  <td>
                    {r.per_minute} за минуту
                    <small>
                      Ошибок подряд {r.failures} /{" "}
                      {r.reason === "five_failures" ? 5 : 3}
                    </small>
                  </td>
                  <td>
                    {r.total} всего
                    <small>
                      Успех {r.ok} · Ошибки {r.failed}
                    </small>
                    {r.interrupted > 0 && (
                      <small>Прервано {r.interrupted}</small>
                    )}
                  </td>
                  <td>
                    {blocked
                      ? "Прокси заблокирован MOBIS"
                      : (label[r.reason] ?? "—")}
                    {blocked && (
                      <small>
                        {r.reason === "manual"
                          ? "Выключен вручную"
                          : "До успешной проверки"}
                      </small>
                    )}
                    {r.since && <small>С {time(r.since)}</small>}
                    {r.retry_at && (
                      <small>
                        {paused
                          ? "Автопроверка на паузе"
                          : "Автопроверка с " + time(r.retry_at)}
                      </small>
                    )}
                  </td>
                  <td>
                    <div className="pa-actions">
                      <button
                        disabled={checksDisabled || wait || r.busy}
                        title={hint}
                        onClick={() => void act(r, "check")}
                      >
                        {checking ? "Проверяем…" : "Проверить"}
                      </button>
                      <button
                        type="button"
                        aria-label={"История запросов прокси №" + r.id}
                        title="История запросов"
                        onClick={() => setHistoryProxy(r.id)}
                      >
                        <History size={14} />
                      </button>
                      <button
                        disabled={wait || r.busy}
                        aria-label={"Изменить " + r.name}
                        title="Изменить"
                        onClick={() => edit(r)}
                      >
                        <Pencil size={14} />
                      </button>
                      <button
                        disabled={wait || r.busy}
                        title="Удалить"
                        aria-label={"Удалить " + r.name}
                        onClick={() => act(r, "delete")}
                      >
                        <Trash2 size={14} />
                      </button>
                      <button
                        className="pa-reset"
                        disabled={wait || r.busy}
                        title={"Сбросить счетчики для «" + r.name + "»"}
                        onClick={() => void act(r, "reset-counters")}
                      >
                        {busy[r.id] === "reset-counters"
                          ? "Сбрасываем…"
                          : "Сбросить счетчики"}
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {!visible.length && (
          <p>
            {data
              ? "Нет прокси по этому фильтру"
              : error
                ? "Нет данных"
                : "Загружаем прокси…"}
          </p>
        )}
      </div>
      {historyProxy !== null && (
        <ProxyHistory
          proxy={historyProxy}
          onClose={() => setHistoryProxy(null)}
        />
      )}
      <Modal
        opened={!!form}
        onClose={() => {
          if (!saving) setForm(null);
        }}
        title={form?.id ? "Прокси №" + form.id : "Новый прокси"}
        centered
      >
        {form && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
            autoComplete="off"
          >
            {rows.some((r) => r.id === form.id && isBlocked(r)) && (
              <div className="pa-warn">
                Изменение настроек не снимает блокировку. После сохранения
                проверьте прокси.
              </div>
            )}
            <TextInput
              label="Название"
              maxLength={100}
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
            <TextInput
              mt="sm"
              required
              label="Адрес прокси"
              placeholder="socks5h://host:port"
              description="Хост провайдера или публичный IP с портом"
              maxLength={300}
              value={form.endpoint}
              onChange={(e) => setForm({ ...form, endpoint: e.target.value })}
            />
            <TextInput
              mt="sm"
              label="Логин"
              maxLength={255}
              value={form.username}
              onChange={(e) => setForm({ ...form, username: e.target.value })}
            />
            <PasswordInput
              mt="sm"
              label="Пароль"
              autoComplete="new-password"
              maxLength={255}
              disabled={form.clear}
              placeholder={
                form.has_password ? "Оставьте пустым для сохранения" : ""
              }
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
            />
            {form.has_password && (
              <Switch
                mt="sm"
                checked={form.clear}
                label="Удалить сохранённый пароль"
                onChange={(e) => setForm({ ...form, clear: e.target.checked })}
              />
            )}
            {formError && (
              <p role="alert" style={{ color: "#a12f20" }}>
                {formError}
              </p>
            )}
            <Button type="submit" fullWidth mt="lg" loading={saving}>
              Сохранить
            </Button>
          </form>
        )}
      </Modal>
    </section>
  );
}
