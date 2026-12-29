import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Autocomplete,
  Button,
  Checkbox,
  Group,
  Modal,
  Select,
  Textarea,
  TextInput,
} from "@mantine/core";
import { api, type Conversation } from "./api";

type Values = Record<string, string>;
type Edition = {
  code: string;
  version: number;
  title: string;
  body: string;
  kind: string;
  trigger: string;
  when: string;
  unless: string;
  rules: string[];
  mode: string;
  fact: string;
  manager_note?: string;
  active: boolean;
  review: string;
  responsible?: string;
  review_due?: string | null;
  fields: string[];
  groups: string[][];
  created_at?: string;
};
const base = "/api/reply-templates";
const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));
export function useTemplates(admin = false) {
  return useQuery({
    queryKey: ["reply-templates", admin],
    queryFn: () => api<Edition[]>(base + (admin ? "/admin" : "")),
  });
}
const modes = [
  { value: "base", label: "Помощник и менеджер" },
  { value: "fact", label: "По подтверждённому факту" },
  { value: "manual", label: "Только менеджер" },
];
const labels: Values = {
  order_no: "Номер заказа",
  part_no: "Артикул",
  date: "Дата",
  days: "Рабочих дней",
  date_or_days: "Срок поставщика",
  amount: "Цена или сумма, USD",
  tracking: "Трек-номер",
  dimensions: "Размеры, см",
  description: "Название детали",
  qty: "Количество",
  ship_day: "День отправки",
  ship_date: "Дата отправки",
  carrier: "Служба доставки",
  tracking_link: "Ссылка для отслеживания",
  item: "Узел или артикул",
  product_link: "Ссылка на товар",
  invoice_id: "Номер счёта PayPal",
};
const shipDays = [
  "today",
  "tomorrow",
  ...[
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
  ].map((d) => "on " + d),
];
const newEdition: Edition = {
  code: "",
  version: 0,
  title: "",
  body: "Hello!\n",
  kind: "",
  trigger: "вопрос",
  when: "",
  unless: "Исключения не заданы",
  rules: [],
  mode: "manual",
  fact: "",
  active: false,
  review: "",
  fields: [],
  groups: [],
};

function Editor({
  initial,
  onClose,
}: {
  initial: Edition;
  onClose: () => void;
}) {
  const cache = useQueryClient();
  const [form, setForm] = useState(initial),
    [history, setHistory] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const versions = useQuery({
    queryKey: ["reply-history", initial.code],
    queryFn: () => api<Edition[]>(base + "/" + initial.code + "/history"),
    enabled: history && !!initial.code,
  });
  function change<K extends keyof Edition>(key: K, value: Edition[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }
  async function save() {
    setBusy(true);
    setError("");
    try {
      await api(
        base + (initial.code ? "/" + initial.code : ""),
        initial.code ? "PUT" : "POST",
        form,
      );
      await cache.invalidateQueries({ queryKey: ["reply-templates"] });
      await cache.invalidateQueries({
        queryKey: ["reply-history", initial.code],
      });
      onClose();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      opened
      onClose={onClose}
      size="lg"
      title={
        initial.code
          ? initial.code + " · Редакция " + initial.version
          : "Новый шаблон"
      }
    >
      <div className="template-form">
        <TextInput
          label="Название"
          value={form.title}
          maxLength={100}
          onChange={(e) => change("title", e.currentTarget.value)}
        />
        <Group grow>
          <TextInput
            label="Тип вопроса"
            value={form.kind}
            onChange={(e) => change("kind", e.currentTarget.value)}
          />
          <Select
            label="Повод"
            data={["вопрос", "событие"]}
            value={form.trigger}
            onChange={(v) => v && change("trigger", v)}
          />
        </Group>
        <Textarea
          label="Когда применять"
          value={form.when}
          onChange={(e) => change("when", e.currentTarget.value)}
          autosize
        />
        <Textarea
          label="Исключения"
          value={form.unless}
          onChange={(e) => change("unless", e.currentTarget.value)}
          autosize
        />
        <TextInput
          label="Связанные правила"
          defaultValue={form.rules.join(", ")}
          onChange={(e) =>
            change(
              "rules",
              e.currentTarget.value.split(/[\s,]+/).filter(Boolean),
            )
          }
        />
        <Select
          label="Кто применяет"
          data={modes}
          value={form.mode}
          onChange={(v) => v && change("mode", v)}
        />
        {form.mode === "fact" && (
          <Textarea
            label="Подтверждающий факт"
            value={form.fact}
            onChange={(e) => change("fact", e.currentTarget.value)}
          />
        )}
        {(form.mode === "fact" || form.code === "T70") && (
          <TextInput
            label="Отметка менеджеру"
            value={form.manager_note || ""}
            maxLength={250}
            onChange={(e) => change("manager_note", e.currentTarget.value)}
          />
        )}
        <Textarea
          label="Английский эталон"
          minRows={7}
          autosize
          value={form.body}
          onChange={(e) => change("body", e.currentTarget.value)}
        />
        <small>
          Метки:{" "}
          {[...new Set([...form.fields, ...form.groups.flat()])]
            .map((k) => labels[k] || k)
            .join(", ") || "нет"}
        </small>
        <Checkbox
          label="Активен"
          checked={form.active}
          onChange={(e) => change("active", e.currentTarget.checked)}
        />
        <TextInput
          label="Причина пометки «проверить»"
          value={form.review}
          onChange={(e) => change("review", e.currentTarget.value)}
        />
        {form.review && (
          <Group grow>
            <TextInput
              label="Ответственный"
              value={form.responsible || ""}
              onChange={(e) => change("responsible", e.currentTarget.value)}
            />
            <TextInput
              type="date"
              label="Срок проверки"
              value={form.review_due || ""}
              onChange={(e) =>
                change("review_due", e.currentTarget.value || null)
              }
            />
          </Group>
        )}
        {error && <Alert color="red">{error}</Alert>}
        <Group>
          <Button loading={busy} onClick={() => void save()}>
            Сохранить редакцию
          </Button>
          {initial.code && (
            <Button variant="light" onClick={() => setHistory(!history)}>
              История редакций
            </Button>
          )}
        </Group>
        {history && versions.error && (
          <Alert color="red">{errorText(versions.error)}</Alert>
        )}
        {history &&
          versions.data?.map((v) => (
            <details key={v.version}>
              <summary>
                Редакция {v.version} ·{" "}
                {new Date(v.created_at!).toLocaleString("ru-RU")}
              </summary>
              <p>
                {v.title} · {v.kind} · {v.trigger} ·{" "}
                {modes.find((m) => m.value === v.mode)?.label} ·{" "}
                {v.active ? "Активен" : "Отключён"}
              </p>
              <p>{v.when}</p>
              <p>{v.unless}</p>
              <p>
                {v.rules.join(", ")} {v.fact}
              </p>
              {v.manager_note && <p>Отметка менеджеру · {v.manager_note}</p>}
              {v.review && (
                <p>
                  {v.review} · {v.responsible} · {v.review_due}
                </p>
              )}
              <pre>{v.body}</pre>
            </details>
          ))}
      </div>
    </Modal>
  );
}

export function TemplateAdmin() {
  const data = useTemplates(true),
    cache = useQueryClient();
  const [search, setSearch] = useState(""),
    [edit, setEdit] = useState<Edition | null>(null),
    [status, setStatus] = useState(""),
    [busy, setBusy] = useState(false);
  async function load() {
    setBusy(true);
    try {
      const r = await api<{ added: number }>(base + "/import", "POST");
      setStatus("Добавлено эталонов: " + r.added);
      await cache.invalidateQueries({ queryKey: ["reply-templates"] });
    } catch (e) {
      setStatus(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const list = (data.data || []).filter((r) =>
    [r.code, r.title, r.kind]
      .join(" ")
      .toLowerCase()
      .includes(search.toLowerCase()),
  );
  return (
    <section className="surface settings-card">
      <h2>Шаблоны {data.data && "(" + data.data.length + ")"}</h2>
      <Group mb="md">
        <TextInput
          aria-label="Поиск шаблонов"
          placeholder="ID, название или тип вопроса"
          value={search}
          onChange={(e) => setSearch(e.currentTarget.value)}
        />
        <Button variant="light" loading={busy} onClick={() => void load()}>
          Загрузить эталоны
        </Button>
        <Button onClick={() => setEdit({ ...newEdition })}>Новый шаблон</Button>
      </Group>
      {status && <p role="status">{status}</p>}
      {data.error && <Alert color="red">{errorText(data.error)}</Alert>}
      <table className="reply-templates-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>Название</th>
            <th>Кто применяет</th>
            <th>Редакция</th>
          </tr>
        </thead>
        <tbody>
          {list.map((r) => (
            <tr key={r.code}>
              <td>{r.code}</td>
              <td>
                <button className="template-link" onClick={() => setEdit(r)}>
                  {r.title}
                </button>
                <small>
                  {r.kind}
                  {r.active ? "" : " · Отключён"}
                  {r.review ? " · Проверить" : ""}
                </small>
              </td>
              <td>{modes.find((m) => m.value === r.mode)?.label}</td>
              <td>{r.version}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {edit && <Editor initial={edit} onClose={() => setEdit(null)} />}
    </section>
  );
}

export function OrderNumberInput({ orderNumbers, value, onChange }: {
  orderNumbers: string[];
  value: string;
  onChange: (value: string) => void;
}) {
  const { t } = useTranslation("v1");
  return (
    <Autocomplete
      label={t("orderNumber")}
      placeholder={t("orderHint")}
      required
      value={value}
      onChange={onChange}
      data={orderNumbers}
      comboboxProps={{ withinPortal: true, zIndex: 400 }}
      filter={({ options, search }) => {
        if (orderNumbers.includes(search)) return options;
        const query = search.trim().toLowerCase();
        return options.filter((o) => "value" in o && o.value.toLowerCase().includes(query));
      }}
    />
  );
}

export function TemplateFill({
  item,
  conversation,
  orderNumbers,
  sourceLanguage,
  onInsert,
  onClose,
  lockLanguage,
}: {
  item: Edition;
  conversation: Conversation;
  orderNumbers: string[];
  sourceLanguage: string;
  lockLanguage: boolean;
  onInsert: (value: string, language: string, proof:string) => void;
  onClose: () => void;
}) {
  const [values, setValues] = useState<Values>({});
  const [groups, setGroups] = useState<Values[][]>(item.groups.map(() => [{}])),
    [dateMode, setDateMode] = useState("date");
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [language, setLanguage] = useState(sourceLanguage || "en");
  const [proof,setProof]=useState("");
  const [preview, setPreview] = useState<string | null>(null);
  // Until edited, the default follows the 1C response even when it arrives after opening.
  function withOrderDefault(fields: Values, keys: string[]) {
    return keys.includes("order_no") ? { order_no: orderNumbers[0] ?? "", ...fields } : fields;
  }
  const filledValues = withOrderDefault(values, item.fields);
  const filledGroups = groups.map((rows, g) =>
    rows.map((row) => withOrderDefault(row, item.groups[g])),
  );
  function scalar(k: string, v: string) {
    setPreview(null);
    setValues((a) => ({ ...a, [k]: v }));
  }
  function group(g: number, next: Values[]) {
    setPreview(null);
    setGroups((all) => all.map((rows, i) => (g === i ? next : rows)));
  }
  function entry(
    k: string,
    fields: Values,
    set: (k: string, v: string) => void,
  ) {
    const value = fields[k] || "",
      props = {
        label: labels[k] || k,
        value,
        required: k !== "description",
        error: k !== "description" && !value ? "Заполните поле" : undefined,
      };
    if (k === "order_no")
      return <OrderNumberInput key={k} orderNumbers={orderNumbers} value={value} onChange={(v) => set(k, v)} />;
    if (item.code === "T19" && ["ship_date", "carrier", "tracking_link"].includes(k))
      return k === "carrier" ? <small key={k}>Служба, ссылка и дата отправки добавятся автоматически при наличии данных.</small> : null;
    if (k === "product_link" && ["T33", "T77"].includes(item.code))
      return <small key={k}>Ссылка на товар добавится по артикулу при подготовке ответа.</small>;
    if (k === "invoice_id")
      return <TextInput key={k} {...props} maxLength={40} pattern="[a-zA-Z0-9-]{1,40}"
        description="Латинские буквы, цифры и дефис" onChange={(e) => set(k, e.currentTarget.value)} />;
    if (k === "ship_day")
      return (
        <Select
          key={k}
          {...props}
          data={shipDays}
          onChange={(v) => set(k, v || "")}
        />
      );
    return (
      <TextInput
        key={k}
        {...props}
        onChange={(e) => set(k, e.currentTarget.value)}
      />
    );
  }
  async function prepare() {
    setBusy(true);
    setError("");
    try {
      const payload = {
        version: item.version,
        conversation_id: conversation.id,
        values: filledValues,
        groups: filledGroups,
        language,
      };
      const r = await api<{ text: string; template_proof:string }>(
        base + "/" + item.code + "/render",
        "POST",
        payload,
      );
      // Keep the displayed order consistent with the preview if the snapshot refreshes.
      setValues(payload.values);
      setGroups(payload.groups);
      setProof(r.template_proof);
      setPreview(r.text);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      opened
      size="lg"
      onClose={onClose}
      title={item.code + " · " + item.title}
    >
      <fieldset className="template-form template-fill" disabled={busy}>
        {item.review && <Alert color="yellow">Проверить · {item.review}</Alert>}
        <details>
          <summary>Когда применять и английский эталон</summary>
          <p>{item.when}</p>
          <p>{item.unless}</p>
          {item.manager_note && <p>Отметка менеджеру · {item.manager_note}</p>}
          <pre>{item.body}</pre>
        </details>
        {item.fields.map((k) =>
          k === "date_or_days" ? (
            <div key={k}>
              <Select
                label="Срок поставщика"
                data={[
                  { value: "date", label: "Дата" },
                  { value: "days", label: "Число рабочих дней" },
                ]}
                value={dateMode}
                onChange={(v) => {
                  if (v) {
                    setDateMode(v);
                    scalar(v === "date" ? "days" : "date", "");
                  }
                }}
              />
              {entry(dateMode, values, scalar)}
            </div>
          ) : (
            entry(k, filledValues, scalar)
          ),
        )}
        {item.groups.map((keys, g) => (
          <fieldset key={g}>
            <legend>
              {item.code === "T39"
                ? ["Готовые позиции", "Недоступные позиции"][g]
                : "Позиции"}
            </legend>
            {filledGroups[g].map((row, i) => (
              <div className="template-item" key={i}>
                {keys.map((k) =>
                  entry(k, row, (name, v) =>
                    group(
                      g,
                      groups[g].map((r, idx) =>
                        idx === i ? { ...r, [name]: v } : r,
                      ),
                    ),
                  ),
                )}
                {groups[g].length > 1 && (
                  <Button
                    variant="subtle"
                    color="red"
                    onClick={() =>
                      group(
                        g,
                        groups[g].filter((_, j) => i !== j),
                      )
                    }
                  >
                    Убрать позицию
                  </Button>
                )}
              </div>
            ))}
            <Button
              size="xs"
              variant="light"
              onClick={() => group(g, [...groups[g], {}])}
            >
              Добавить позицию
            </Button>
          </fieldset>
        ))}
        {sourceLanguage !== "en" && !lockLanguage && (
          <Select
            label="Язык текста для редактора"
            value={language}
            data={[
              { value: "en", label: "English" },
              { value: sourceLanguage, label: sourceLanguage.toUpperCase() },
            ]}
            onChange={(v) => {
              if (v) {
                setLanguage(v);
                setPreview(null);
              }
            }}
          />
        )}
        {error && <Alert color="red">{error}</Alert>}
        {preview && <pre>{preview}</pre>}
        {preview === null ? (
          <Button loading={busy} onClick={() => void prepare()}>
            Подготовить текст
          </Button>
        ) : (
          <Button onClick={() => onInsert(preview, language,proof)}>
            Вставить в редактор
          </Button>
        )}
      </fieldset>
    </Modal>
  );
}
