import { useState, useEffect } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Modal,
  Radio,
  Stack,
  Text,
  TextInput,
  Badge,
  Group,
} from "@mantine/core";
import {
  FileText,
  Search,
  Settings,
  PackageCheck,
  RefreshCw,
} from "lucide-react";
import { api } from "./api";
import "./ems.css";

type Address = {
  name: string;
  phone: string;
  street: string;
  city: string;
  region: string;
  postal: string;
  email: string;
};
type Sender = Address & { mobile: string };
type Line = {
  part: string;
  qty: number;
  description: string;
  grams: number;
  hs: string;
  origin: string;
  cents: number;
};
type Options = {
  service: "31" | "32";
  category: "Sample" | "Merchandise";
  export_required: boolean;
  export_number: string;
  export_split: boolean;
};
type Parcel = Options & {
  recipient: Address;
  country: string;
  tax_id: string;
  gross: number;
  length: number;
  width: number;
  height: number;
  items: Line[];
};
type Match = {
  id: string;
  number: string;
  channel: string;
  date: string;
  project: string;
  country: string;
};
type Invoice = {
  id: string;
  number: string;
  channel: string;
  date: string;
  carrier: string;
  demo: boolean;
  blocked: string[];
  issues: string[];
  revision: string;
  sender: Sender;
  parcel: Parcel;
  declaration: Omit<Line, "part">;
};
type Config = {
  mode: "dev" | "production";
  sender: Sender;
  missing: string[];
  configured?: Record<string, boolean>;
};
type Doc = {
  id: string;
  reference?: string;
  existing?: boolean;
  options?: Options;
  number?: string;
  created: string;
  state: string;
  tracking: string;
  mode: string;
  error: string;
  printable: boolean;
  issues?: string[];
};
const endpoint = "/api/ems";
const demo = "00000000-0000-4000-8000-000000000001";
const labels: Record<keyof Sender, string> = {
  name: "Имя или компания",
  street: "Улица, дом, офис",
  city: "Город",
  region: "Регион",
  postal: "Индекс",
  phone: "Телефон",
  email: "Email",
  mobile: "Мобильный",
};
const keys: Record<string, string> = {
  key: "Ключ API",
  security: "Ключ шифрования · 보안키",
  customer: "Номер клиента · custno",
  approval: "Договор · apprno",
};
const states: Record<string, string> = {
  requesting: "Запрос в EMS",
  saving: "S3 не подтверждён",
  ready: "В S3",
  uncertain: "Нужна проверка",
  rejected: "Отклонено",
};
const usd = (cents: number) => (cents / 100).toFixed(2) + " USD";

type IssueMode = "dev" | "production" | "preview";
type Request = { mode: IssueMode } | { mode: "regenerate"; doc: Doc };

function ShippingDialog({ request, invoice, close, submit }: {
  request: Request;
  invoice?: Invoice;
  close: () => void;
  submit: (values: Options) => void;
}) {
  const dev = request.mode === "dev";
  const live = request.mode === "production";
  const source = request.mode === "regenerate" ? request.doc.options : invoice?.parcel;
  const number = request.mode === "regenerate" ? request.doc.number : invoice?.number;
  const [service, setService] = useState(source?.service ?? "31");
  const [category, setCategory] = useState(source?.category ?? "Sample");
  const [required, setRequired] = useState(source?.export_required ?? false);
  const [declaration, setDeclaration] = useState(source?.export_number ?? "");
  const [split, setSplit] = useState(source?.export_split ?? false);
  const standardExport = required && service === "31";
  const invalid = standardExport && (live || dev || !!declaration) && !/^[A-Z0-9]{14,15}$/.test(declaration);
  const demoExport = standardExport && dev && invoice?.demo;
  return (
    <Modal opened onClose={close} centered size="md" zIndex={1200}
      title={<Text fw={650}>Параметры EMS · {number}</Text>}
      closeButtonProps={{ "aria-label": "Закрыть параметры EMS" }}>
      <Stack gap="md">
        <Radio.Group label="Тип вложения" value={category}
          onChange={(v) => setCategory(v === "Merchandise" ? "Merchandise" : "Sample")}>
          <Group mt={8} gap="sm" justify="space-between">
            <Radio value="Sample" label="Sample 상품견본" />
            <Radio value="Merchandise" label="Merchandise 상품" />
          </Group>
        </Radio.Group>
        <Radio.Group label="Сервис" value={service}
          onChange={(v) => setService(v === "32" ? "32" : "31")}>
          <Group mt={8} gap="xl">
            <Radio value="31" label="EMS" />
            <Radio value="32" label="EMS Premium" />
          </Group>
        </Radio.Group>
        <Checkbox label="수출면장건 · Требуется экспортная декларация"
          checked={required} onChange={(e) => setRequired(e.currentTarget.checked)} />
        {standardExport && (demoExport ? (
          <Alert color="orange">Для теста с номером декларации откройте накладную из 1С.</Alert>
        ) : (
          <Stack gap="xs">
            <TextInput label="Номер экспортной декларации" required={live || dev}
              description="14–15 латинских букв или цифр. Обязателен для передачи в EMS."
              value={declaration} maxLength={15}
              onChange={(e) => setDeclaration(e.currentTarget.value.trim().toUpperCase())}
              error={invalid && declaration ? "Проверьте формат номера" : undefined} />
            <Checkbox label="Декларация охватывает несколько посылок"
              description="По этому треку отправляется одна посылка."
              checked={split} onChange={(e) => setSplit(e.currentTarget.checked)} />
          </Stack>
        ))}
        <Text size="sm" fw={500} c="teal.9">요금후납 · Постоплата по договору</Text>
        {live && invoice ? (
          <Alert color="orange" title="Реальная заявка на забор посылки">
            <Text size="sm" fw={600}>
              {service === "32" ? "EMS Premium" : "EMS"} · {category} · {invoice.parcel.gross} г
            </Text>
            <Text size="sm">
              {invoice.parcel.recipient.name} · {invoice.parcel.recipient.city} · {invoice.parcel.country}
            </Text>
            <Text size="sm" mt="xs">
              Проверьте адрес, тип вложения, описание и код HS. После подтверждения
              Korea Post получит данные отправителя, получателя и товаров.
            </Text>
          </Alert>
        ) : dev ? (
          <Alert color="orange">
            В тестовый API Korea Post будут переданы данные отправителя, получателя,
            товаров и выбранные параметры. Реальная отправка не создаётся.
          </Alert>
        ) : (
          <Text size="sm" c="dimmed">
            {request.mode === "regenerate" ? "Предыдущий PDF и трек сохранятся. " : ""}
            Предпросмотр без передачи данных в Korea Post.
          </Text>
        )}
        <Group justify="flex-end" gap="xs">
          <Button variant="default" onClick={close}>Отмена</Button>
          <Button disabled={invalid || demoExport} onClick={() => submit({
            service, category, export_required: required,
            export_number: standardExport ? declaration : "",
            export_split: standardExport && split,
          })}>
            {live ? "Зарегистрировать в Korea Post" : dev ? "Передать в тестовый API" : "Создать PDF"}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}

function AddressFields<T extends Address>({
  value,
  change,
}: {
  value: T;
  change: (v: T) => void;
}) {
  return (
    <>
      {(Object.keys(labels) as (keyof Sender)[])
        .filter((k) => k in value)
        .map((k) => (
          <TextInput
            key={k}
            className={k === "street" ? "ems-street" : ""}
            label={labels[k]}
            size="xs"
            value={String(value[k as keyof T] ?? "")}
            onChange={(e) => change({ ...value, [k]: e.currentTarget.value })}
          />
        ))}
    </>
  );
}

const documentsPath = (id?: string) =>
  endpoint + "/documents" + (id ? "?invoice_id=" + id : "");
async function readInvoice(id: string) {
  const result = await api<Invoice>(endpoint + "/invoices/" + id);
  if (result.id !== id) throw new Error("Не совпадает идентификатор накладной.");
  return {
    ...result,
    originalOrigins: result.parcel.items.map((row) => row.origin),
  };
}

export function Ems({ admin, invoiceId }: { admin: boolean; invoiceId?: string }) {
  const [request, setRequest] = useState<Request>();
  const [cfg, setCfg] = useState<Config>(),
    [configOpen, setConfigOpen] = useState(false),
    [secrets, setSecrets] = useState<Record<string, string>>({});
  const [query, setQuery] = useState(""),
    [matches, setMatches] = useState<Match[]>(),
    [invoice, setInvoice] = useState<Invoice & { originalOrigins: string[] }>(),
    [docs, setDocs] = useState<Doc[]>([]);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [note, setNote] = useState("");
  const run = async (f: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setError("");
    setNote("");
    try {
      await f();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const recent = async (id?: string) =>
    setDocs(await api<Doc[]>(documentsPath(invoiceId ?? id)));
  useEffect(() => {
    let mounted = true;
    setBusy(true);
    const report = (e: Error) => {
      if (mounted) setError(e.message);
    };
    void Promise.all([
      api<Config>(endpoint + "/settings")
        .then((c) => { if (mounted) setCfg(c); }).catch(report),
      api<Doc[]>(documentsPath(invoiceId))
        .then((d) => { if (mounted) setDocs(d); }).catch(report),
      invoiceId && readInvoice(invoiceId)
        .then((v) => { if (mounted) setInvoice(v); }).catch(report),
    ]).finally(() => { if (mounted) setBusy(false); });
    return () => {
      mounted = false;
    };
  }, [invoiceId]);
  const open = async (id: string) => {
    setInvoice(undefined);
    setDocs([]);
    setInvoice(await readInvoice(id));
    await recent(id);
  };
  const p = invoice?.parcel;
  const live = cfg?.mode === "production";
  const registered = invoice && docs.find((d) => d.mode === "production" && d.state !== "rejected");
  const update = (patch: Partial<Parcel>) => {
    if (invoice) {
      setInvoice({
        ...invoice,
        parcel: { ...invoice.parcel, ...patch },
        issues: [],
      });
      setNote("");
      setError("");
    }
  };
  const regenerate = async (doc: Doc, options: Options) => {
    const next = await api<Doc>(
      endpoint + "/documents/" + doc.id + "/regenerate",
      "POST",
      options,
    );
    await recent(invoice?.id);
    setNote(
      "Предпросмотр добавлен в список. Предыдущий PDF сохранён. " +
        (next.issues?.join(" · ") || ""),
    );
  };
  const issue = async (mode: IssueMode, options: Options) => {
    if (!invoice || !p) return;
    const parcel = { ...p, ...options };
    update(options);
    const d = await api<Doc>(
      endpoint + "/invoices/" + invoice.id + "/documents",
      "POST",
      { mode, parcel, revision: invoice.revision, confirm: mode !== "preview" },
    );
    setInvoice({ ...invoice, parcel, issues: d.issues || [] });
    setNote(
      d.existing
        ? "Заявка по этой накладной уже есть. Повторный запрос в Korea Post не отправлен."
        : d.printable
        ? "PDF готов. Откройте его в списке документов."
        : "Проверьте результат запроса в списке документов.",
    );
    await recent(invoice.id);
  };
  return (
    <section className="ems-panel surface">
      {request && (
        <ShippingDialog request={request} invoice={invoice}
          close={() => setRequest(undefined)}
          submit={(options) => {
            setRequest(undefined);
            void run(() => request.mode === "regenerate"
              ? regenerate(request.doc, options)
              : issue(request.mode, options));
          }} />
      )}
      <fieldset disabled={busy}>
        <Group justify="space-between" mb="sm">
          <Group gap="xs">
            {cfg && (
              <Badge color={live ? "teal" : "orange"} variant="light" size="lg">
                {live ? "Рабочий режим" : "Тестовый режим"}
              </Badge>
            )}
            {cfg && <span>{live
              ? "Регистрация в Korea Post после подтверждения"
              : "Без отправки посылки и вызова курьера"}</span>}
          </Group>
          {admin && cfg && (
            <Button
              size="xs"
              variant="subtle"
              leftSection={<Settings size={15} />}
              onClick={() => {
                setConfigOpen(!configOpen);
                setSecrets({});
                if (configOpen)
                  void run(async () =>
                    setCfg(await api<Config>(endpoint + "/settings")),
                  );
              }}
            >
              {configOpen ? "Закрыть настройки" : "Настройки EMS"}
            </Button>
          )}
        </Group>
        {cfg && configOpen && admin && (
          <form
            className="ems-section"
            autoComplete="off"
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                setCfg(
                  await api<Config>(endpoint + "/settings", "PUT", {
                    sender: cfg.sender,
                    credentials: secrets,
                  }),
                );
                setSecrets({});
                setConfigOpen(false);
                if (invoice) await open(invoice.id);
                setNote("Настройки сохранены");
              });
            }}
          >
            <h3>Отправитель в Корее</h3>
            <div className="ems-grid">
              <AddressFields
                value={cfg.sender}
                change={(sender) => setCfg({ ...cfg, sender })}
              />
            </div>
            <h3>Договор Korea Post</h3>
            <div className="ems-grid">
              {Object.entries(keys).map(([k, label]) => (
                <TextInput
                  key={k}
                  label={label}
                  size="xs"
                  type="password"
                  autoComplete="new-password"
                  value={secrets[k] || ""}
                  placeholder={
                    cfg.configured?.[k] ? "Уже сохранено" : "Не заполнено"
                  }
                  onChange={(e) =>
                    setSecrets({ ...secrets, [k]: e.currentTarget.value })
                  }
                />
              ))}
            </div>
            <p>
              Пустые поля договора сохраняют прежние значения.
            </p>
            <Button type="submit" size="sm">
              Сохранить настройки
            </Button>
          </form>
        )}
        {!invoiceId && <form
          className="ems-search"
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => {
              setMatches(undefined);
              setInvoice(undefined);
              setDocs([]);
              const data = await api<{ invoices: Match[] }>(
                endpoint + "/search",
                "POST",
                { number: query.trim() },
              );
              setMatches(data.invoices);
              if (data.invoices.length === 1) await open(data.invoices[0].id);
            });
          }}
        >
          <TextInput
            label="Расходная накладная 1С"
            maxLength={100}
            placeholder="Номер 1С или заказа в канале продаж"
            value={query}
            onChange={(e) => {
              setQuery(e.currentTarget.value);
              setInvoice(undefined);
              setMatches(undefined);
              setDocs([]);
              setError("");
              setNote("");
            }}
          />
          <Button
            disabled={!query.trim()}
            type="submit"
            leftSection={<Search size={16} />}
          >
            Найти
          </Button>
          <Button
            variant="light"
            type="button"
            onClick={() =>
              void run(async () => {
                setMatches(undefined);
                setQuery("");
                await open(demo);
              })
            }
          >
            Демо без 1С
          </Button>
          <Button
            variant="subtle"
            type="button"
            onClick={() =>
              void run(async () => {
                setMatches(undefined);
                setQuery("");
                setInvoice(undefined);
                await recent();
              })
            }
          >
            Все PDF
          </Button>
        </form>}
        {matches?.length === 0 && (
          <p>Накладная не найдена. Проверьте полный номер с префиксом.</p>
        )}
        {matches && matches.length > 1 && (
          <div className="ems-section">
            <h3>Выберите накладную</h3>
            {matches.slice(0, 20).map((m) => (
              <Button
                variant="subtle"
                key={m.id}
                onClick={() => void run(() => open(m.id))}
              >
                {[m.number, m.channel, m.date, m.project, m.country]
                  .filter(Boolean)
                  .join(" · ")}
              </Button>
            ))}
            {matches.length > 20 && (
              <p>Показаны первые 20 совпадений. Уточните номер.</p>
            )}
          </div>
        )}
        {invoice && p && (
          <>
            <div className="ems-section">
              <Group justify="space-between">
                <h3>
                  {invoice.demo ? "Учебная накладная" : "Накладная"} №{" "}
                  {invoice.number} {invoice.channel && " · " + invoice.channel}{" "}
                  {invoice.date && " · " + invoice.date}
                </h3>
                <span>Перевозчик в 1С · {invoice.carrier || "не указан"}</span>
              </Group>
              {invoice.blocked.length > 0 && (
                <Alert color="orange">
                  {invoice.blocked.join(" ")} Доступен просмотр.
                </Alert>
              )}
              <h3>Получатель</h3>
              <div className="ems-grid">
                <AddressFields
                  value={p.recipient}
                  change={(recipient) => update({ recipient })}
                />
                <TextInput
                  label="Страна · ISO"
                  size="xs"
                  maxLength={2}
                  value={p.country}
                  onChange={(e) =>
                    update({ country: e.currentTarget.value.toUpperCase() })
                  }
                />
                <TextInput
                  label="Налоговый номер"
                  size="xs"
                  value={p.tax_id}
                  onChange={(e) => update({ tax_id: e.currentTarget.value })}
                />
              </div>
              <h3>Посылка</h3>
              <div className="ems-grid">
                {(
                  [
                    [
                      "gross",
                      invoice.demo ? "Общий вес, г" : "Общий вес из 1С, г",
                    ],
                    ["length", "Длина, см"],
                    ["width", "Ширина, см"],
                    ["height", "Высота, см"],
                  ] as const
                ).map(([key, title]) => (
                  <TextInput
                    key={key}
                    type="number"
                    min={1}
                    size="xs"
                    label={title}
                    readOnly={key === "gross"}
                    value={p[key] || ""}
                    onChange={(e) =>
                      update({ [key]: Number(e.currentTarget.value) })
                    }
                  />
                ))}
              </div>
              <h3>Товары для CN23</h3>
              <div className="ems-scroll">
                <table>
                  <thead>
                    <tr>
                      {[
                        "Наименование",
                        "Шт.",
                        "Вес 1 шт., г",
                        "HS-код",
                        "Страна",
                        "Сумма",
                      ].map((t) => (
                        <th key={t}>{t}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td>{invoice.declaration.description}</td>
                      <td>{invoice.declaration.qty}</td>
                      <td>{invoice.declaration.grams || "—"}</td>
                      <td>{invoice.declaration.hs}</td>
                      <td>
                        {invoice.declaration.origin ||
                          (new Set(invoice.originalOrigins.filter(Boolean))
                            .size > 1 ? (
                            <span>Разные страны</span>
                          ) : (
                            <TextInput
                              size="xs"
                              aria-label="Страна производства CAR PARTS"
                              maxLength={2}
                              placeholder="Код страны"
                              value={
                                p.items.find(
                                  (_, i) => !invoice.originalOrigins[i],
                                )?.origin || ""
                              }
                              onChange={(e) => {
                                const origin =
                                  e.currentTarget.value.toUpperCase();
                                update({
                                  items: p.items.map((row, i) => ({
                                    ...row,
                                    origin:
                                      invoice.originalOrigins[i] || origin,
                                  })),
                                });
                              }}
                            />
                          ))}
                      </td>
                      <td>{usd(invoice.declaration.cents)}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <p>
                Вес одной штуки рассчитывается из общего веса и количества по
                накладной с округлением до грамма. Сверьте общий код и описание
                с составом отправления перед использованием данных для таможни.
              </p>
              <p>
                Отправитель ·{" "}
                {[
                  invoice.sender.name,
                  invoice.sender.city,
                  invoice.sender.phone,
                ]
                  .filter(Boolean)
                  .join(" · ") || "Укажите в настройках EMS"}
              </p>
              {invoice.issues.length > 0 && (
                <Alert color="orange" title="Проверьте данные для EMS">
                  {invoice.issues.join(" · ")}
                </Alert>
              )}
              {!!cfg?.missing.length && (
                <p>
                  Для регистрации заполните в настройках EMS следующие поля —{" "}
                  {cfg.missing.join(", ")}.
                </p>
              )}
              {invoice.demo && (
                <p>
                  {live ? "Для учебной накладной доступен только предпросмотр."
                    : "В демо используются вымышленные данные. Для теста API оставьте их без правок."}
                </p>
              )}
              {registered && (
                <Alert color={registered.printable ? "teal" : "orange"}>
                  {registered.printable
                    ? "Квитанция уже оформлена. Трек " + registered.tracking + ". Для печати откройте бланк ниже."
                    : "Заявка уже передана на обработку. Проверьте её статус в списке документов."}
                </Alert>
              )}
              <Group mt="md">
                <Button
                  leftSection={<FileText size={16} />}
                  onClick={() => setRequest({ mode: "preview" })}
                >
                  Предпросмотр PDF
                </Button>
                {!(live && invoice.demo) && <Button
                  variant={live ? "filled" : "light"}
                  color={live ? "teal" : undefined}
                  leftSection={<PackageCheck size={16} />}
                  disabled={
                    !cfg?.mode || !!cfg.missing.length || !!invoice.blocked.length ||
                    (live && !!registered)
                  }
                  onClick={() => cfg && setRequest({ mode: cfg.mode })}
                >
                  {live ? "Оформить EMS с трек-номером" : "Тест EMS с трек-номером"}
                </Button>}
              </Group>
              <small>
                Предпросмотр не передаёт данные в Korea Post. Правки действуют
                только для документа EMS.
              </small>
            </div>
          </>
        )}
        {busy && <p role="status">Обработка…</p>}
        {error && (
          <Alert color="red" role="alert">
            {error}
          </Alert>
        )}
        {note && (
          <Alert color="blue" role="status">
            {note}
          </Alert>
        )}
        <div className="ems-section">
          <Group justify="space-between">
            <h3>
              {invoiceId || invoice ? "Документы накладной" : "Последние документы EMS"}
            </h3>
            <Button
              size="compact-xs"
              variant="subtle"
              leftSection={<RefreshCw size={13} />}
              onClick={() => void run(() => recent(invoice?.id))}
            >
              Обновить
            </Button>
          </Group>
          {!docs.length && <p>Документов пока нет.</p>}
          {docs.some((d) => d.printable) && (
            <small>
              «Перегенерировать» создаёт новый предпросмотр по актуальной
              накладной из 1С. Старый PDF и трек сохраняются. Новая заявка в EMS
              не подаётся.
            </small>
          )}
          {docs.map((d) => (
            <div key={d.id} className="ems-doc">
              <Group gap="sm">
                <b>{d.number}</b>
                <span>{new Date(d.created).toLocaleString("ru-RU")}</span>
                <span>{d.mode === "production" ? "Заявка Korea Post" : d.mode === "dev" ? "Тест EMS" : "Предпросмотр"}</span>
                {d.options && <span>
                  {d.options.service === "32" ? "EMS Premium" : "EMS"} · {d.options.category}
                  {d.options.export_required && " · 수출면장건"}
                </span>}
                {d.tracking && <strong>{d.tracking}</strong>}
                <Badge color={d.state === "ready" ? "teal" : "orange"}>
                  {states[d.state] || d.state}
                </Badge>
                {d.printable && (
                  <>
                    <Button
                      size="xs"
                      component="a"
                      target="_blank"
                      rel="noopener noreferrer"
                      href={
                        endpoint + "/documents/" + d.id + "/pdf?label_only=true"
                      }
                    >
                      Бланк EMS · A4
                    </Button>
                    <Button
                      size="xs"
                      variant="light"
                      component="a"
                      target="_blank"
                      rel="noopener noreferrer"
                      href={endpoint + "/documents/" + d.id + "/pdf"}
                    >
                      PDF с инвойсом
                    </Button>
                    <Button
                      size="xs"
                      variant="subtle"
                      leftSection={<RefreshCw size={14} />}
                      title="Создать новый PDF по текущим данным накладной без отправки в Korea Post"
                      onClick={() => setRequest({ mode: "regenerate", doc: d })}
                    >
                      Перегенерировать
                    </Button>
                  </>
                )}
                {d.state === "saving" && (
                  <Button
                    variant="light"
                    size="xs"
                    onClick={() =>
                      void run(async () => {
                        await api(
                          endpoint + "/documents/" + d.id + "/save",
                          "POST",
                        );
                        await recent(invoice?.id);
                      })
                    }
                  >
                    Повторить запись в S3
                  </Button>
                )}
              </Group>
              {d.error && <p role="alert">{d.error}</p>}
              {d.reference && !d.printable && <p>Номер для сверки с Korea Post · {d.reference}</p>}
            </div>
          ))}
        </div>
      </fieldset>
    </section>
  );
}
