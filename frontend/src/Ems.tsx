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
  Search,
  Settings,
  PackageCheck,
  RefreshCw,
} from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { EmsFee, type PostalFee } from "./EmsFee";
import {
  AddressFields, checkGoods, countryName, countryText, InvoiceLines, shippingItems, usd,
  AmountSummary, CarrierWarning, useInvoiceShipping, type InvoiceTotals, type Address, type AmountMode, type Line, type Sender, type Valuation,
} from "./ShippingFields";
import "./ems.css";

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
type Exporter = Sender & { registration: string };
type Invoice = {
  invoice_number: string;
  valuation?: Valuation;
  invoice_totals?: InvoiceTotals;
  amountMode?: AmountMode;
  id: string;
  number: string;
  channel: string;
  date: string;
  carrier: string;
  carrier_mismatch: boolean;
  demo: boolean;
  blocked: string[];
  current_tracking?: string;
  issues: string[];
  revision: string;
  region_source?: "onec" | "geonames" | "empty" | "manual" | "pending";
  sender: Exporter;
  parcel: Parcel;
};
type Config = {
  mode: "dev" | "production";
  sender: Sender;
  exporter?: Exporter;
  exporter_error?: string;
  missing: string[];
  configured?: Record<string, boolean>;
};
type Doc = PostalFee & {
  reservation?: string;
  previous_id?: string;
  previous_tracking?: string;
  replaced_by?: string;
  country?: string;
  invoice_id?: string;
  channel?: string;
  id: string;
  reference?: string;
  existing?: boolean;
  onec_sync?: string;
  options?: Options & { hs_code?: string };
  line_count?: number;
  number?: string;
  created: string;
  state: string;
  tracking: string;
  mode: string;
  error: string;
  rejected_hs?: string | null;
  rejected_lines?: {index: number; part: string}[];
  printable: boolean;
  issues?: string[];
};
const endpoint = "/api/ems";
const demo = "00000000-0000-4000-8000-000000000001";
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
type IssueMode = Config["mode"];
type Request = { mode: IssueMode; previous?: Doc };
const labelButtons = {
  a4: "Бланк EMS · A4",
  label_printer: "Бланк EMS · Label Printer",
  small_label: "Бланк · EMS Small Label",
};
type LabelFormat = keyof typeof labelButtons;

function ExporterDetails({ sender }: { sender: Exporter }) {
  const { name, registration, street, city, region, postal, phone, mobile, email } = sender;
  const place = [postal, city, region?.toLowerCase() !== city?.toLowerCase() && region, street, "KR"];
  return (
    <p>
      Отправитель · <b>{name}</b>{registration && <> · REG NO {registration}</>}<br />
      {place.filter(Boolean).join(", ")}<br />
      {[phone, mobile !== phone && mobile, email].filter(Boolean).join(" · ")}
    </p>
  );
}

function LabelFormatPicker({ value, onChange }: {
  value: LabelFormat;
  onChange: (format: LabelFormat) => void;
}) {
  return (
    <Radio.Group label="Формат квитанции" value={value}
      onChange={(v) => onChange(v === "label_printer" || v === "small_label" ? v : "a4")}>
      <Group mt={8} gap="md">
        <Radio value="a4" label="A4" />
        <Radio value="label_printer" label="Label Printer · 4 × 6″" />
        <Radio value="small_label" label="EMS Small Label" />
      </Group>
      {value === "label_printer" && (
        <Text size="xs" mt={6}>
          Этикетка 101,6 × 152,4 мм. Печатайте в масштабе 100 %. PDF с инвойсом останется на A4.
        </Text>
      )}
      {value === "small_label" && (
        <Text size="xs" mt={6}>
          Длинный бланк с перфорацией 107,1 × 271,2 мм. Печатайте в масштабе 100 % без подгонки.
          Сначала проверьте совмещение на одном бланке.
        </Text>
      )}
    </Radio.Group>
  );
}

function tracksDiffer(invoice: Invoice, previous?: Doc) {
  return (invoice.current_tracking || "") !== (previous?.tracking || "");
}

const emsName = (service: Options["service"]) => service === "32" ? "EMS Premium" : "EMS";

function ShippingDialog({ request, invoice, selectedService, close, submit }: {
  request: Request;
  invoice: Invoice;
  selectedService?: Options["service"];
  close: () => void;
  submit: (values: Options, format: LabelFormat, includeShipping: boolean) => void;
}) {
  const dev = request.mode === "dev";
  const live = request.mode === "production";
  const { previous } = request;
  const mismatch = live && tracksDiffer(invoice, previous);
  const needsConsent = !!previous || mismatch;
  const shipping = useInvoiceShipping(invoice.invoice_totals, invoice.amountMode, invoice.parcel.items);
  const [accepted, setAccepted] = useState(false);
  const [format, setFormat] = useState<LabelFormat>("a4");
  const source = previous?.options ?? invoice.parcel;
  const number = invoice.number;
  const [manualService, setService] = useState(source?.service ?? "31");
  const service = selectedService ?? manualService;
  const [category, setCategory] = useState(source?.category ?? "Sample");
  const [required, setRequired] = useState(source?.export_required ?? false);
  const [declaration, setDeclaration] = useState(source?.export_number ?? "");
  const [split, setSplit] = useState(source?.export_split ?? false);
  const standardExport = required && service === "31";
  const invalid = standardExport && !/^[A-Z0-9]{14,15}$/.test(declaration);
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
        {selectedService ? <Text size="sm">Тариф · <b>{emsName(service)}</b></Text> :
        <Radio.Group label="Сервис" value={service}
          onChange={(v) => setService(v === "32" ? "32" : "31")}>
          <Group mt={8} gap="xl">
            <Radio value="31" label="EMS" />
            <Radio value="32" label="EMS Premium" />
          </Group>
        </Radio.Group>}
        <LabelFormatPicker value={format} onChange={setFormat} />
        <CarrierWarning invoice={invoice} service={emsName(service)} />
        <Text size="sm">
          В комплекте бланк EMS и Commercial Invoice. В инвойс и заявку Korea Post попадут
          все позиции ({invoice.parcel.items.length}) на сумму {usd(invoice.parcel.items.reduce((v, i) => v + i.cents, 0))}.
        </Text>
        <Text size="sm" style={{ overflowWrap: "anywhere" }}>
          HS-коды по порядку строк · {invoice.parcel.items.map(item => item.hs).join(", ")}
        </Text>
        <AmountSummary info={invoice.valuation} mode={invoice.amountMode} />
        {!invoice.demo && shipping.control}
        <Checkbox label="수출면장건 · Требуется экспортная декларация"
          checked={required} onChange={(e) => setRequired(e.currentTarget.checked)} />
        {standardExport && (demoExport ? (
          <Alert color="orange">Для теста с номером декларации откройте накладную из 1С.</Alert>
        ) : (
          <Stack gap="xs">
            <TextInput label="Номер экспортной декларации" required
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
        {live ? (
          <Alert color="orange" title="Реальная заявка на забор посылки">
            <Text size="sm" fw={700} mb="xs">
              {previous ? "Перевыпустить квитанцию с новым треком?" : "Оформить квитанцию в Korea Post?"}
            </Text>
            <Text size="sm" fw={600}>
              {service === "32" ? "EMS Premium" : "EMS"} · {category} · {invoice.parcel.gross} г
            </Text>
            <Text size="sm">
              {invoice.parcel.recipient.name} · {invoice.parcel.recipient.city} · {countryText(invoice.parcel.country)}
            </Text>
            <Text size="sm" mt="xs">
              Проверьте адрес, тип вложения, описание и код HS. После подтверждения
              Korea Post получит данные отправителя, получателя и товаров.
            </Text>
            {mismatch ? <Text size="sm" mt="xs" fw={600}>
              {previous && <>Основной трек ERP · {previous.tracking}. </>}
              {invoice.current_tracking
                ? <>Новый трек заменит <strong>{invoice.current_tracking}</strong> в 1С. Прежний номер сохранится в истории ERP. </>
                : <>В 1С трек не указан. Новый номер будет записан в накладную. </>}
              Korea Post получит новую заявку на забор. Новый трек станет основным в ERP.
              Предыдущие отправления не отменятся.
            </Text> : previous && <Text size="sm" mt="xs" fw={600}>
              Korea Post получит ещё одну заявку на забор. Новый трек станет основным в ERP
              и заменит {previous.tracking} в 1С. Старая заявка не отменится.
            </Text>}
          </Alert>
        ) : (
          <Alert color="orange">
            В тестовый API Korea Post будут переданы данные отправителя, получателя,
            товаров и выбранные параметры. Реальная отправка не создаётся.
          </Alert>
        )}
        {needsConsent && <Checkbox checked={accepted} onChange={(e) => setAccepted(e.currentTarget.checked)}
          label={mismatch
            ? invoice.current_tracking
              ? "Подтверждаю новую заявку и замену указанного трека в 1С."
              : "Подтверждаю новую заявку и запись нового трека в 1С."
            : "Подтверждаю новую заявку. Прежняя заявка останется действующей."} />}
        <Group justify="flex-end" gap="xs">
          <Button variant="default" onClick={close}>Отмена</Button>
          <Button disabled={invalid || demoExport || shipping.blocked || (needsConsent && !accepted)} onClick={() => submit({
            service, category, export_required: required,
            export_number: standardExport ? declaration : "",
            export_split: standardExport && split,
          }, format, shipping.included)}>
            {needsConsent ? "Получить новый трек" : live ? "Зарегистрировать в Korea Post" : "Передать в тестовый API"}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}

const documentsPath = (id?: string) =>
  endpoint + "/documents" + (id ? "?invoice_id=" + id : "");
async function readInvoice(id: string) {
  const result = await api<Invoice>(endpoint + "/invoices/" + id);
  if (result.id !== id) throw new Error("Не совпадает идентификатор накладной.");
  return {
    ...result,
    originalItems: result.parcel.items,
  };
}

export function Ems({ admin, invoiceId, editHs, selectedService, historyOnly }: {
  admin: boolean; invoiceId?: string; editHs?: { index: number; part: string };
  selectedService?: Options["service"]; historyOnly?: boolean;
}) {
  const [focusHs, setFocusHs] = useState(editHs);
  const queries = useQueryClient();
  const refreshOrders = (id: string) => {
    void queries.invalidateQueries({ queryKey: ["onec-order", id] });
    void queries.invalidateQueries({ queryKey: ["onec-orders"] });
  };
  const [request, setRequest] = useState<Request>();
  const [labelFormat, setLabelFormat] = useState<LabelFormat>("a4");
  const [cfg, setCfg] = useState<Config>(),
    [configOpen, setConfigOpen] = useState(false),
    [secrets, setSecrets] = useState<Record<string, string>>({});
  const [query, setQuery] = useState(""),
    [matches, setMatches] = useState<Match[]>(),
    [invoice, setInvoice] = useState<Invoice & { originalItems: Line[] }>(),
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
  const [offset, setOffset] = useState<number | null>(null);
  const recent = async (id?: string) => {
    const list = await api<Doc[]>(documentsPath(invoiceId ?? id));
    setDocs(list.filter((d) => d.mode !== "preview"));
    setOffset(list.length === 20 ? 20 : null);
  };
  const more = async () => {
    if (!offset) return;
    const list = await api<Doc[]>(documentsPath() + "?offset=" + offset);
    setDocs((previous) => [
      ...previous,
      ...list.filter((d) => d.mode !== "preview" && !previous.some((row) => row.id === d.id)),
    ]);
    setOffset(list.length === 20 ? offset + 20 : null);
  };
  useEffect(() => {
    let mounted = true;
    setLabelFormat("a4");
    setBusy(true);
    const report = (e: Error) => {
      if (mounted) setError(e.message);
    };
    void Promise.all([
      api<Config>(endpoint + "/settings")
        .then((c) => { if (mounted) setCfg(c); }).catch(report),
      api<Doc[]>(documentsPath(invoiceId))
        .then((d) => {
          if (mounted) {
            setDocs(d.filter((item) => item.mode !== "preview"));
            setOffset(d.length === 20 ? 20 : null);
          }
        }).catch(report),
      invoiceId && !historyOnly && readInvoice(invoiceId)
        .then((v) => { if (mounted) setInvoice(v); }).catch(report),
    ]).finally(() => { if (mounted) setBusy(false); });
    return () => {
      mounted = false;
    };
  }, [invoiceId, historyOnly]);
  const open = async (id: string) => {
    setLabelFormat("a4");
    setInvoice(undefined);
    setDocs([]);
    setInvoice(await readInvoice(id));
    await recent(id);
  };
  const p = invoice?.parcel;
  const items = p?.items ?? [];
  const itemsBlocked = checkGoods(items, p?.gross ?? 0).itemsBlocked ||
    (!!invoice?.valuation && !invoice.amountMode);
  const live = cfg?.mode === "production";
  const addressId = invoice?.id;
  const country = p?.country;
  const rejectedHs = new Set<string>();
  const byLine = new Map<number, Set<string>>();
  for (const d of docs) {
    if (d.invoice_id !== addressId || d.mode !== cfg?.mode) continue;
    if (d.state === "ready" || d.state === "saving") break;
    if (d.country !== country || d.state !== "rejected" || !d.rejected_hs) continue;
    rejectedHs.add(d.rejected_hs);
    for (const {index, part} of d.rejected_lines ?? []) {
      if (items[index]?.part !== part) continue;
      const codes = byLine.get(index) ?? new Set<string>();
      codes.add(d.rejected_hs);
      byLine.set(index, codes);
    }
  }
  const postal = p?.recipient.postal;
  const pending = invoice?.region_source === "pending";
  useEffect(() => {
    if (!pending || !country || !postal) return;
    let active = true;
    const apply = (region: string) => {
      if (!active) return;
      setInvoice((current) => {
        if (!current || current.id !== addressId || current.region_source !== "pending" ||
            current.parcel.country !== country || current.parcel.recipient.postal !== postal) return current;
        const recipient = { ...current.parcel.recipient, region };
        return {
          ...current,
          region_source: region ? "geonames" : "empty",
          parcel: { ...current.parcel, recipient },
        };
      });
    };
    const timer = window.setTimeout(() => {
      void api<{ region: string }>(endpoint + "/region", "POST", { country, postal })
        .then((r) => apply(r.region), () => apply(""));
    }, 350);
    return () => { active = false; window.clearTimeout(timer); };
  }, [addressId, country, postal, pending]);
  const registered = invoice && docs.find((d) => d.mode === "production" && d.printable && !d.replaced_by);
  const waiting = invoice && docs.some((d) => d.mode === "production" &&
    (d.state === "requesting" || d.state === "uncertain"));
  const mismatch = live && invoice && !invoice.blocked.length && !waiting &&
    registered?.onec_sync !== "pending" && tracksDiffer(invoice, registered);
  const update = (patch: Partial<Parcel>, amountMode = invoice?.amountMode) => {
    if (invoice) {
      const before = invoice.parcel;
      const parcel = { ...before, ...patch };
      let source = invoice.region_source;
      if (parcel.recipient.region !== before.recipient.region) {
        source = "manual";
      } else if (source && source !== "onec" && source !== "manual" &&
                 (parcel.country !== before.country || parcel.recipient.postal !== before.recipient.postal)) {
        // Never submit an old suggestion for an edited country or postal code.
        parcel.recipient = { ...parcel.recipient, region: "" };
        source = parcel.country.trim().length === 2 && parcel.recipient.postal.trim() ? "pending" : "empty";
      }
      setInvoice({
        ...invoice,
        amountMode,
        region_source: source,
        parcel,
        issues: [],
      });
      setNote("");
      setError("");
    }
  };
  const syncTrack = async (doc: Doc) => {
    const result = await api<Doc>(endpoint + "/documents/" + doc.id + "/sync-tracking", "POST");
    if (invoice || invoiceId) refreshOrders(invoice?.id ?? invoiceId!);
    else void queries.invalidateQueries({ queryKey: ["onec-orders"] });
    await recent(invoice?.id);
    if (invoice && result.onec_sync === "synced") setInvoice(await readInvoice(invoice.id));
    setNote(result.onec_sync === "synced" ? "Трек записан в 1С." :
      result.onec_sync === "conflict" ? "Сверьте накладную в 1С." :
      "1С пока не подтвердила запись. ERP повторит попытку автоматически.");
  };
  const issue = async ({ mode, previous }: Request, options: Options, format: LabelFormat,
                       includeShipping: boolean) => {
    if (!invoice || !p) return;
    const parcel = { ...p, ...options, items: shippingItems(p.items) };
    update(options);
    const d = await api<Doc>(
      endpoint + "/invoices/" + invoice.id + "/documents",
      "POST",
      { mode, parcel, revision: invoice.revision, confirm: true, amount_mode: invoice.amountMode,
        include_shipping: includeShipping,
        ...(mode === "production" && tracksDiffer(invoice, previous) && { confirm_mismatch: true }),
        ...(previous && { reissue_of: previous.id, confirm_reissue: true }) },
    ).catch(async (err) => {
      await recent(invoice.id).catch(() => undefined);
      throw err;
    });
    if (d.printable) setLabelFormat(format);
    if (d.mode === "production" && (d.tracking || d.rejected_hs)) refreshOrders(invoice.id);
    setInvoice({ ...invoice, parcel, issues: d.issues || [] });
    if (d.state === "rejected" && d.rejected_hs) {
      const index = parcel.items.findIndex(item => item.hs === d.rejected_hs);
      if (index >= 0) setFocusHs({ index, part: parcel.items[index].part });
    }
    setNote(
      d.existing
        ? "Заявка по этой накладной уже есть. Повторный запрос в Korea Post не отправлен."
        : d.printable
        ? "PDF готов. Откройте его в списке документов."
        : "Проверьте результат запроса в списке документов.",
    );
    await recent(invoice.id);
    if (d.mode === "production" && d.tracking) setInvoice(await readInvoice(invoice.id));
  };
  return (
    <section className="ems-panel surface">
      {request && invoice && (
        <ShippingDialog request={request} invoice={invoice} selectedService={selectedService}
          close={() => setRequest(undefined)}
          submit={(options, format, includeShipping) => {
            setRequest(undefined);
            void run(() => issue(request, options, format, includeShipping));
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
            {selectedService && <b>{emsName(selectedService)}</b>}
            {cfg && !historyOnly && <span>{live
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
            <h3>Отправитель EMS и EMS Premium</h3>
            {cfg.exporter && <ExporterDetails sender={cfg.exporter} />}
            {cfg.exporter_error && <Alert color="orange">{cfg.exporter_error}</Alert>}
            <p>
              Для EMS и EMS Premium используется email из этого поля. Если оставить его пустым,
              ERP возьмёт почту из профиля Koravto. Регион и мобильный номер нужны, если их
              нет в профиле. Номер с кодом 010 подходит и для мобильного.
            </p>
            <div className="ems-grid">
              {(["region", "mobile", "email"] as const).map((key) => (
                <TextInput
                  key={key}
                  label={{ region: "Регион", mobile: "Мобильный телефон", email: "Email отправителя EMS" }[key]}
                  size="xs"
                  value={cfg.sender[key]}
                  onChange={(e) => setCfg({
                    ...cfg, sender: { ...cfg.sender, [key]: e.currentTarget.value },
                  })}
                />
              ))}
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
          {cfg?.mode === "dev" && <Button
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
          </Button>}
          <Button
            variant="subtle"
            type="button"
            onClick={() =>
              void run(async () => {
                setMatches(undefined);
                setQuery("");
                setInvoice(undefined);
                setLabelFormat("a4");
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
                {[m.number, m.channel, m.date, m.project, countryText(m.country)]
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
              <h3>Получатель</h3>
              <div className="ems-grid">
                <AddressFields
                  value={p.recipient}
                  regionLabel="Регион (Province code)"
                  change={(recipient) => update({ recipient })}
                />
                <TextInput
                  label="Страна получателя"
                  size="xs"
                  readOnly
                  value={countryName(p.country)}
                  placeholder="Укажите код страны"
                />
                <TextInput
                  label="Код страны"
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
              {pending && <small role="status">Ищем регион по индексу…</small>}
              {invoice.region_source === "geonames" && (
                <small>
                  Регион определён по индексу. Проверьте его перед отправкой.{" "}
                  <a href="https://www.geonames.org/" target="_blank" rel="noreferrer">GeoNames</a>
                  {" · "}
                  <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a>
                  {p.country === "GB" && " · Contains Royal Mail data © Royal Mail copyright and database right 2022."}
                </small>
              )}
              {invoice.region_source === "empty" && (
                <small>Не удалось однозначно определить регион. Укажите его вручную.</small>
              )}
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
              <h3>Товары для EMS и Commercial Invoice</h3>
              <p>
                Бланк EMS содержит {items.length > 4 ? "первые 4 позиции" : "все позиции"} и ссылку на инвойс.
                В инвойс и Korea Post передаются все строки накладной. Сверьте HS-коды из ERP и заполните пропуски.
              </p>
              <InvoiceLines items={items} original={invoice.originalItems} gross={p.gross}
                valuation={invoice.valuation} mode={invoice.amountMode}
                changeItems={(lines, mode) => update({items: lines}, mode)}
                carrier="EMS" rejectedHs={byLine}
                focusHs={!busy && focusHs && items[focusHs.index]?.part === focusHs.part ? focusHs.index : undefined}
                onHsFocused={() => setFocusHs(undefined)} />
              {rejectedHs.size > 0 && <Alert color="orange" title="Korea Post уже отклоняла заявки по этой накладной">
                В ответах ERR-223 указаны HS-коды {Array.from(rejectedHs).join(", ")}.
                {" "}Нажмите на HS-код в строке товара, чтобы увидеть варианты из{" "}
                <a href="https://ems.epost.go.kr/front.EmsSearchHscode.postal?openGubun=Y" target="_blank" rel="noreferrer">справочника Korea Post</a>.
              </Alert>}
              {invoice.invoice_number && <p>Commercial Invoice · <b>{invoice.invoice_number}</b></p>}
              <ExporterDetails sender={invoice.sender} />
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
              {invoice.demo && !live && <p>Для теста API оставьте вымышленные данные без правок.</p>}
              <CarrierWarning invoice={invoice}
                service={emsName(selectedService ?? registered?.options?.service ?? p.service)} />
              {invoice.blocked.length > 0 && (
                <Alert color="orange" title="Оформление недоступно">
                  {invoice.blocked.join(" ")}
                </Alert>
              )}
              {waiting && <Alert color="orange">
                Заявка уже передана. До подтверждения результата новая регистрация заблокирована.
              </Alert>}
              {mismatch && <Alert color="orange">
                {invoice.current_tracking
                  ? <>В 1С указан трек <strong>{invoice.current_tracking}</strong>.
                    {registered ? " В ERP другой основной трек." : " В ERP ещё нет квитанции EMS."}
                    {" "}После подтверждения новый трек заменит прежний в 1С. Старый номер останется в истории ERP.</>
                  : "В 1С нет трека. После подтверждения новая квитанция станет основной, а её трек запишется в 1С."}
              </Alert>}
              {registered && (
                <Alert color="teal">
                  Основной трек <strong>{registered.tracking}</strong><EmsFee fee={registered} />
                  <Text size="sm">Для повторной печати откройте бланк из истории ниже.</Text>
                </Alert>
              )}
              <Group mt="md">
                {live && registered ? <Button
                  variant="light" leftSection={<RefreshCw size={16} />}
                  disabled={pending || itemsBlocked || !!cfg.missing.length || !!invoice.blocked.length || !!waiting ||
                    registered.state !== "ready" || !["synced", "conflict"].includes(registered.onec_sync || "")}
                  onClick={() => setRequest({ mode: "production", previous: registered })}
                >
                  Перевыпустить квитанцию
                </Button> : !(live && invoice.demo) && <Button
                  variant={live ? "filled" : "light"}
                  color={live ? "teal" : undefined}
                  leftSection={<PackageCheck size={16} />}
                  disabled={
                    pending || itemsBlocked || !cfg?.mode || !!cfg.missing.length || !!invoice.blocked.length ||
                    !!waiting || (!live && !!invoice.current_tracking)
                  }
                  onClick={() => cfg && setRequest({ mode: cfg.mode })}
                >
                  {live ? "Оформить EMS с трек-номером" : "Тест EMS с трек-номером"}
                </Button>}
              </Group>
              <small>При выпуске ERP сохранит бланк EMS и инвойс в одном PDF.</small>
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
              {invoiceId || invoice ? "История квитанций накладной" : "История квитанций EMS"}
            </h3>
            <Button
              size="compact-xs"
              variant="subtle"
              leftSection={<RefreshCw size={13} />}
              onClick={() => void run(async () => {
                await recent(invoice?.id);
                if (invoice && (waiting || registered || invoice.valuation)) {
                  const fresh = await readInvoice(invoice.id);
                  if (fresh.revision !== invoice.revision) setInvoice(fresh);
                }
              })}
            >
              Обновить
            </Button>
          </Group>
          {docs.some(d => d.printable) && (
            <Stack gap={6} mb="sm">
              <LabelFormatPicker value={labelFormat} onChange={setLabelFormat} />
              <Text size="xs" c="dimmed">Для смены формата перевыпуск квитанции не нужен.</Text>
            </Stack>
          )}
          {!docs.length && <p>Документов пока нет.</p>}
          {docs.map((d) => (
            <div key={d.id} className="ems-doc">
              <Group gap="sm">
                {!invoiceId && !invoice && d.invoice_id ? (
                  <Button size="compact-xs" variant="light" onClick={() => void run(() => open(d.invoice_id!))}>
                    {[d.number, d.channel].filter(Boolean).join(" · ")}
                  </Button>
                ) : <b>{[d.number, d.channel].filter(Boolean).join(" · ")}</b>}
                {d.country && <span>{countryText(d.country)}</span>}
                <span>{new Date(d.created).toLocaleString("ru-RU")}</span>
                <span>{d.mode === "production" ? "Заявка Korea Post" : "Тест EMS"}</span>
                {d.options && <span>
                  {d.options.service === "32" ? "EMS Premium" : "EMS"} · {d.options.category}
                  {d.line_count && ` · Позиций в инвойсе ${d.line_count}`}
                  {d.options.hs_code && ` · HS ${d.options.hs_code}`}
                  {d.options.export_required && " · 수출면장건"}
                </span>}
                {d.reservation && <span>№ {d.reservation}</span>}
                {d.tracking && <span><strong>{d.tracking}</strong><EmsFee fee={d} /></span>}
                {d.mode === "production" && d.printable && (
                  d.replaced_by ? <Badge color="gray">Предыдущая · без отмены</Badge> :
                  <Badge color="blue">Основная</Badge>
                )}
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
                        endpoint + "/documents/" + d.id + "/pdf?label_only=true" +
                        (labelFormat === "a4" ? "" : "&label_format=" + labelFormat)
                      }
                    >
                      {labelButtons[labelFormat]}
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
                  </>
                )}
                {!d.replaced_by && d.onec_sync === "synced" && (!invoice || invoice.current_tracking === d.tracking) &&
                  <Badge color="teal">Трек в 1С</Badge>}
                {!d.replaced_by && d.onec_sync === "pending" && (
                  <Button size="xs" variant="light" onClick={() => void run(() => syncTrack(d))}>
                    Повторить запись трека в 1С
                  </Button>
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
              {d.previous_tracking && <p>Трек в 1С до оформления · <strong>{d.previous_tracking}</strong></p>}
              {!d.replaced_by && d.onec_sync === "pending" && (
                <p role="status">Трек в ERP. Запись в 1С ожидает подтверждения и повторится автоматически.</p>
              )}
              {!d.replaced_by && d.onec_sync === "conflict" && (
                <p role="alert">1С отклонила запись трека. Сверьте номер накладной, статус и трек в 1С.</p>
              )}
              {d.error && <p role="alert">{d.error}</p>}
              {d.reference && !d.printable && <p>Номер для сверки с Korea Post · {d.reference}</p>}
            </div>
          ))}
          {!invoiceId && !invoice && offset && (
            <Button size="xs" variant="light" onClick={() => void run(more)}>Показать ещё</Button>
          )}
        </div>
      </fieldset>
    </section>
  );
}
