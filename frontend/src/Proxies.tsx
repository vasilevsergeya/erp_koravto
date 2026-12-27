import { useEffect, useRef, useState } from "react";
import { Modal, TextInput, PasswordInput, Button, Switch } from "@mantine/core";
import { Activity, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { api } from "./api";
import "./proxies.css";
type Row = {
  id: number;
  revision: number;
  name: string;
  endpoint: string;
  username: string;
  has_password: boolean;
  reason: string;
  since: number | null;
  retry_at: number | null;
  last: string | null;
  last_at: number | null;
  checked_at: number | null;
  health: string | null;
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
type Data = {
  proxies: Row[];
  capacity: number;
  pending: number;
  dispatcher?: Dispatcher;
  drafts?: Draft[] | null;
};
type Form = Pick<
  Row,
  "id" | "revision" | "name" | "endpoint" | "username" | "has_password"
> & { password: string; clear: boolean };
const base = "/api/admin/proxies";
const label: Record<string, string> = {
  ok: "Работает",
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

function Monitor({
  status,
  drafts,
  resume,
  resuming,
}: {
  status: Dispatcher;
  drafts: Data["drafts"];
  resume: (at: number) => void;
  resuming: boolean;
}) {
  const { queued, paused, reason, paused_at, retry_at } = status;
  return (
    <section className="pa-monitor" aria-label="Диспетчер MOBIS">
      {paused && (
        <div className="pa-pause" role="status">
          <div>
            <strong>Обращения к MOBIS приостановлены</strong>
            <div>
              {label[reason] ?? "Пауза"} · с {time(paused_at)}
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
          </div>
          {reason === "blocked" && paused_at !== null && !retry_at && (
            <Button
              size="xs"
              color="orange.9"
              loading={resuming}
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
          <span>Интервал от {status.interval.toLocaleString("ru-RU")} с</span>
        </div>
        <div>
          <b>В очереди · выполняется {status.active}</b>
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
  const [data, setData] = useState<Data>(),
    [error, setError] = useState(""),
    [note, setNote] = useState(""),
    [filter, setFilter] = useState("all");
  const [form, setForm] = useState<Form | null>(null),
    [formError, setFormError] = useState(""),
    [saving, setSaving] = useState(false),
    [busy, setBusy] = useState<number[]>([]);
  const [batch, setBatch] = useState(false),
    [progress, setProgress] = useState(0),
    [resuming, setResuming] = useState(false);
  const generation = useRef(0),
    mounted = useRef(true),
    stopChecks = useRef(false);
  async function refresh() {
    const stamp = ++generation.current;
    try {
      const v = await api<Data>(base);
      if (stamp === generation.current) {
        if (v.dispatcher?.paused) stopChecks.current = true;
        setData(v);
        setError("");
      }
    } catch (e) {
      if (stamp === generation.current) setError(msg(e));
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
    active = rows.filter((r) => !r.reason).length,
    paused = data?.dispatcher?.paused;
  const visible = rows.filter(
    (r) =>
      filter === "all" ||
      (filter === "off" ? r.reason : filter === "bad" ? r.failures : !r.reason),
  );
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
  async function act(r: Row, action: string, group = false) {
    if (
      action === "delete" &&
      !confirm("Удалить «" + r.name + "» из списка прокси?")
    )
      return false;
    setBusy((b) => [...b, r.id]);
    try {
      const result = await api<Data>(base + "/" + r.id + "/" + action, "POST", {
        revision: r.revision,
      });
      if (result.dispatcher?.paused) stopChecks.current = true;
      const row = result.proxies.find((x) => x.id === r.id);
      if (!group)
        setNote(
          action === "check"
            ? r.name + " · " + (label[row?.health || ""] ?? "Проверен")
            : action === "delete"
              ? "Прокси удалён"
              : "Настройки обновлены",
        );
      return action !== "check" || row?.health === "ok";
    } catch (e) {
      if (group) stopChecks.current = true;
      else setNote(msg(e));
      return false;
    } finally {
      setBusy((b) => b.filter((i) => i !== r.id));
      if (!group) void refresh();
    }
  }
  async function checkAll() {
    if (paused) return;
    stopChecks.current = false;
    setBatch(true);
    setProgress(0);
    setNote("");
    const queue = rows.slice();
    let ok = 0;
    async function run() {
      while (queue.length && mounted.current && !stopChecks.current) {
        const r = queue.shift()!;
        if (await act(r, "check", true)) ok++;
        setProgress((n) => n + 1);
      }
    }
    await Promise.all([run(), run(), run()]);
    setNote(
      stopChecks.current
        ? "Проверка прервана. Обновляем состояние прокси."
        : "Проверка завершена. Работают " + ok + " из " + rows.length + ".",
    );
    setBatch(false);
    void refresh();
  }
  async function resume(paused_at: number) {
    if (
      !confirm(
        "MOBIS подтвердил восстановление доступа? Возобновятся обращения к поставщику и штатные проверки. Отключённые прокси останутся вне ротации до успешной проверки.",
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
          <button
            disabled={paused || batch || !!busy.length || !rows.length}
            onClick={checkAll}
          >
            <Activity size={15} />
            {batch
              ? "Проверено " + progress + " / " + rows.length
              : "Проверить все"}
          </button>
          <button
            className="pa-add"
            title={
              rows.length === data?.capacity
                ? "Все 20 мест заняты. Измените существующую запись."
                : "Добавить прокси"
            }
            disabled={!data || rows.length >= data.capacity}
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
          drafts={data.drafts}
          resume={resume}
          resuming={resuming}
        />
      )}
      <div className="pa-info">
        Интервал 2 с на прокси · До 5 неудачных попыток на запрос ·{" "}
        {paused
          ? "Проверки приостановлены"
          : "Автопроверка отключённых каждые 30 мин"}
        <details>
          <summary>Правила ротации</summary>Отключение после 3 ошибок подряд или
          3 ответов от 6 с среди последних 5. Для возврата медленного прокси
          нужен успешный ответ быстрее 4 с. Выключенные вручную остаются вне
          ротации. При отключении уходит письмо администратору.
        </details>
      </div>
      {data?.pending ? (
        <div className="pa-warn">
          Ожидают отправки уведомлений — {data.pending}
        </div>
      ) : null}
      {error ? (
        <div className="pa-warn" role="alert">
          {error}
        </div>
      ) : (
        note && <div role="status">{note}</div>
      )}
      <div className="pa-scroll">
        <table>
          <thead>
            <tr>
              {[
                "№",
                "Ротация",
                "Название и адрес",
                "Проверка MOBIS",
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
              const wait = busy.includes(r.id),
                result =
                  r.checked_at &&
                  (!r.last_at || r.checked_at >= r.last_at - 0.1)
                    ? r.health
                    : r.last;
              return (
                <tr key={r.id} className={r.reason ? "pa-off" : ""}>
                  <td>{r.id}</td>
                  <td>
                    <Switch
                      color="teal"
                      size="sm"
                      checked={!r.reason}
                      disabled={wait || (paused && !!r.reason)}
                      aria-label={"Ротация " + r.name}
                      onChange={() => act(r, r.reason ? "enable" : "disable")}
                    />
                    <small>
                      {r.reason ? "Выкл." : r.busy ? "Занят" : "Вкл."}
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
                      {result ? label[result] : "Нет данных"}
                    </span>
                    <small>{time(r.last_at)}</small>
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
                    {label[r.reason] ?? "—"}
                    {r.since && <small>С {time(r.since)}</small>}
                    {!paused && r.retry_at && (
                      <small>Проверка {time(r.retry_at)}</small>
                    )}
                  </td>
                  <td>
                    <div className="pa-actions">
                      <button
                        disabled={paused || wait || batch || r.busy}
                        onClick={() => act(r, "check")}
                      >
                        {wait ? "…" : "Проверить"}
                      </button>
                      <button
                        disabled={wait}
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
