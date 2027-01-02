import { adjustmentText } from "./customs";
import { useReloadPosition } from "./reloadPosition";
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import {
  ActionIcon, Alert, Button, Drawer, Group, Loader, Modal, NativeSelect, Pagination, Select, TextInput,
} from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowLeft, ArrowUp, ArrowUpDown, Calculator, ChevronDown, ChevronRight, Download, Ellipsis, ListFilter, PackageCheck, RefreshCw, RotateCcw, Search, X } from "lucide-react";
import { api, type Conversation } from "./api";
import { ChannelLink } from "./CustomerMarks";
import type { DialogOrder } from "./OneCCustomerDetails";
import { Fedex } from "./Fedex";
import { checkPackage, PackageFields, type PackageCatalog, type Packaging, type Packing } from "./ShipmentPackage";
import { Ems, emsLabelUrl, postageFreeTitle, postageTitle } from "./Ems";
import { usd } from "./ShippingFields";
import type { ShipmentOrder } from "./ShipmentForm";
import { TrackingNumber, type Delivery } from "./TrackingNumber";
import { PurchaseStatus, type PurchaseProgress } from "./ProcurementProgress";
import { OrderSupplement } from "./OrderSupplement";
import "./order-register.css";

type Order = {
  id: string;
  number: string;
  channel: string;
  date: string;
  client: string;
  client_code: string;
  project: string;
  amount: string;
  currency: string;
  currency_name: string;
  country: string;
  country_name: string;
  status: string;
  procurement?: PurchaseProgress | null;
  tracking: string;
  delivery?: Delivery | null;
  latest_tracking: string;
  latest_delivery?: Delivery | null;
  latest_fees?: Record<string, string>;
  linked_dialogs?: Conversation["linked_dialogs"];
};
type Choices = { projects: string[]; countries: string[]; statuses: string[] };
type OrderPage = { total: number; orders: Order[]; filters?: Choices | null };
type Filters = {
  date_from: string;
  date_to: string;
  project: string | null;
  country: string | null;
  status: string | null;
};
const clearFilters: Filters = { date_from: "", date_to: "", project: null, country: null, status: null };
const sortLabels = {
  order: "Номер заказа",
  number: "Номер 1С",
  date: "Дата",
  client: "Клиент",
  client_code: "Код клиента",
  amount: "Итого",
  project: "Канал продаж",
  country: "Страна",
  status: "Статус",
};
type SortKey = keyof typeof sortLabels;
type Sorting = { key: SortKey; direction: "asc" | "desc" };
const newest: Sorting = { key: "date", direction: "desc" };
const columns: SortKey[][] = [
  ["order", "number"], ["date"], ["client", "client_code"], ["amount"],
  ["project"], ["country"], ["status"],
];
const shortLabels: Partial<Record<SortKey, string>> = { order: "Заказ", number: "№ 1С", client_code: "Код" };
const sortOptions = Object.entries(sortLabels).map(([value, label]) => ({ value, label }));

function OrderChoice({ label, options, value, onChange }: {
  label: string;
  options: string[];
  value: string | null;
  onChange: (value: string | null) => void;
}) {
  const values = new Set(options);
  if (value !== null) values.add(value);
  // A distinct value for an unset 1C field keeps clearing the control equivalent to "Все".
  const choices = Array.from(values).sort((a, b) => a.localeCompare(b, "ru", { numeric: true }))
    .map(v => ({ value: "v:" + v, label: v || "Не указано" }));
  return (
    <Select label={label} size="xs" placeholder="Все" searchable clearable
      clearButtonProps={{ "aria-label": "Очистить фильтр «" + label + "»" }}
      data={choices} nothingFoundMessage="Нет совпадений" maxDropdownHeight={280}
      value={value === null ? null : "v:" + value}
      onChange={v => onChange(v === null ? null : v.slice(2))} />
  );
}

type Item = {
  part: string;
  kind: string;
  kind_name: string;
  description: string;
  qty: string;
  received_qty?: string | null;
  price: string;
  amount: string;
  weight_kg: string | null;
  hs: string;
  ems_rejected_hs?: string;
  origin: string;
};
type ShippingReceipt = {
  id: string;
  carrier: "fedex" | "ems";
  created: string;
  tracking: string;
  delivery: Delivery;
  archived: "" | "cancelled" | "replaced";
  has_invoice: boolean;
  has_postage_free_label?: boolean;
  package_summary?: string;
  fees: Record<string, string>;
  customs?: {
    total_cents: number;
    items: {
      part: string; sku: string; description: string; qty: number; unit_usd: string; rounding_cents?: number | null;
      cents: number; grams: number; hs: string; origin: string;
    }[];
  } | null;
};
type Detail = Order & PackageCatalog & {
  shipping_receipts?: ShippingReceipt[];
  posted: boolean;
  closed: boolean;
  returns: boolean;
  carrier: string;
  weight_kg: string | null;
  length: string;
  width: string;
  height: string;
  fedex_packaging?: Packaging | null;
  company: string;
  recipient: {
    name: string;
    street: string;
    postal: string;
    region: string;
    city: string;
    phone: string;
    email: string;
  };
  items: Item[];
  receipt_status?: "ok" | "forbidden" | "unavailable" | "legacy";
  extra_received?: {part: string; kind: string; description: string; received_qty: string}[];
  payment: string;
  supplement_status?: string;
  supplement_amount?: string;
  shipping: string;
  discount: string;
  extra: string;
  refunded: string;
  comment: string;
  client_comment: string;
};

const endpoint = "/api/onec-orders";
const numberFormat = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 6 });
const moneyFormat = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 4 });
const display = (s: string) => s || "—";
const currency = (o: Order) => o.currency_name || o.currency;
const total = (o: Order) => [moneyFormat.format(Number(o.amount)), currency(o)].filter(Boolean).join(" ");
const country = (o: Order) => display(o.country_name || o.country);
const measure = (s: string | null) => Number(s) > 0 ? numberFormat.format(Number(s)) : "—";
const orderNumber = (o: Order) => o.channel || o.number;
const day = (s: string) => s.slice(0, 10).split("-").reverse().join(".");
const time = (s: string) => s.slice(11, 16);


type Rate = {
  name: string;
  service: string | null;
  amount: string | null;
  currency: "USD" | "KRW" | null;
  usd: string | null;
  delivery_date: string | null;
  calculated_date?: boolean;
  error: string | null;
};
type Estimate = { order: Detail; missing: string[]; options: Rate[] };

const rateUsd = (rate: Rate) => rate.currency === "USD" ? rate.amount : rate.usd;
const canIssue = (rate: Rate) => !rate.error && !!rate.service && !!rate.amount;

function compareRates(a: Rate, b: Rate) {
  const missingA = !!a.error || !a.amount;
  const missingB = !!b.error || !b.amount;
  if (missingA || missingB) return Number(missingA) - Number(missingB);

  // Compare the displayed USD prices first, then any unconverted KRW quotes.
  const usdA = rateUsd(a);
  const usdB = rateUsd(b);
  if (usdA && usdB) return Number(usdA) - Number(usdB);
  if (usdA || usdB) return usdA ? -1 : 1;
  return Number(a.amount) - Number(b.amount);
}

function RatePrice({ rate }: { rate: Rate }) {
  const dollars = rateUsd(rate);
  return (
    <td className="oc-num">
      <b>{dollars ? moneyFormat.format(Number(dollars)) + " USD" : "Нет курса USD"}</b>
      {rate.currency === "KRW" && rate.amount && <small>{numberFormat.format(Number(rate.amount))} ₩</small>}
    </td>
  );
}

function EstimateTable({ estimate, selected, onSelect, onIssue }: {
  estimate: Estimate; selected?: Rate; onSelect: (rate: Rate) => void; onIssue: (service: string) => void;
}) {
  const group = useId();
  const service = selected?.service;
  const carrier = service === "31" ? "EMS" : service === "32" ? "EMS Premium" : "FedEx";
  if (estimate.missing.length) return (
    <Alert color="orange" role="alert" mt="sm" title="Недостаточно данных для расчёта">
      Заполните недостающие поля и повторите расчёт — {estimate.missing.join(", ")}.
    </Alert>
  );
  return (
    <section className="oc-delivery" aria-label="Варианты доставки" aria-live="polite">
      <h3>Варианты доставки</h3>
      <table className="oc-table">
        <thead><tr>
          <th>Служба и тариф</th><th className="oc-num">Стоимость</th><th>Дата доставки</th>
        </tr></thead>
        <tbody>
          {estimate.options.map((rate, index) => (
            <tr key={index} className={selected === rate ? "oc-rate-selected" : undefined}>
              <td>
                <label className="oc-rate">
                  <input type="radio" name={group} value={rate.service ?? ""}
                    disabled={!canIssue(rate)}
                    checked={selected === rate} onChange={() => onSelect(rate)} />
                  <b>{rate.name}</b>
                </label>
                {!rate.error && !rate.service && <small>Только расчёт, выпуск недоступен</small>}
              </td>
              {rate.error ? <td colSpan={2} className="oc-issue">{rate.error}</td> : <>
                <RatePrice rate={rate} />
                <td title={rate.calculated_date ? "Расчётная дата по максимальному сроку" : undefined}>
                  {rate.delivery_date ? day(rate.delivery_date) : "Дата не указана"}
                </td>
              </>}
            </tr>
          ))}
        </tbody>
      </table>
      <div className="oc-issue-action">
        <Button size="sm" variant="default" leftSection={<PackageCheck size={17} />}
          disabled={!service} onClick={() => service && onIssue(service)}>
          {service ? "Сформировать квитанцию " + carrier : "Сформировать квитанцию"}
        </Button>
      </div>
      <p>Расчёт на одну посылку. Тарифы FedEx по договору, EMS по калькулятору Korea Post.
        Без наценки и пошлин. Даты ориентировочные.
        {estimate.options.some(rate => rate.calculated_date) &&
          " Если перевозчик указал срок в днях, берём максимальный срок от даты расчёта в Корее, пропуская субботу и воскресенье. Праздники и таможенные задержки не учтены."}</p>
    </section>
  );
}

function OrderLinks({ links = [] }: { links: Order["linked_dialogs"] }) {
  const whatsapp = links.filter(link => link.channel === "whatsapp");
  const email = links.filter(link => link.channel === "email");
  if (!whatsapp.length && !email.length) return null;
  return (
    <span className="oc-channels" onClick={event => event.stopPropagation()}>
      {!!whatsapp.length && <ChannelLink links={whatsapp} />}
      {!!email.length && <ChannelLink links={email} />}
    </span>
  );
}

type HsTarget = { index: number; part: string };
type ShippingPanel =
  | { carrier: "fedex"; service?: string }
  | { carrier: "ems"; service?: "31" | "32"; editHs?: HsTarget };

const issuedAt = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short" });

function receiptPrice(code: string, value: string) {
  const amount = Number(value);
  if (code === "USD") return "$" + amount.toFixed(2);
  return numberFormat.format(amount) + (code === "KRW" ? " ₩" : " " + code);
}

function LatestReceiptFee({ fees = {} }: { fees?: Order["latest_fees"] }) {
  const codes = fees.KRW && fees.USD ? ["KRW", "USD"] : Object.keys(fees);
  if (!codes.length) return <small>Тариф не сохранён</small>;
  return (
    <div className="oc-receipt-fee">
      Квитанция
      {codes.map(code => <span key={code}>{receiptPrice(code, fees[code])}</span>)}
      {fees.KRW && !fees.USD && <small>Нет курса USD</small>}
      {fees.USD && !fees.KRW && <small>Нет курса KRW</small>}
    </div>
  );
}

const unitPrice = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 6 });

function DeclaredGoods({ doc, carrier }: { doc: ShippingReceipt; carrier: string }) {
  const [opened, setOpened] = useState(false);
  const goods = doc.customs;
  if (!goods) return <small>Нет сохранённых данных о товарах</small>;
  return <>
    <button className="oc-declaration" type="button" aria-haspopup="dialog" onClick={() => setOpened(true)}>
      <span>Customs value · {usd(goods.total_cents)}</span>
      <span>Товары · {goods.items.length}<ChevronRight size={14} aria-hidden /></span>
    </button>
    {opened && <Modal opened onClose={() => setOpened(false)} size="min(900px, 100vw)" centered zIndex={1200}
      title={`Товары в квитанции · ${carrier} · ${doc.tracking}`} closeButtonProps={{ "aria-label": "Закрыть товары" }}>
      <div className="oc-declared-goods">
        <Group justify="space-between" mb="sm" gap="xs">
          <strong>Customs value · {usd(goods.total_cents)}</strong>
          <span>Передано {issuedAt.format(new Date(doc.created))}</span>
        </Group>
        <div className="oc-declared-scroll">
          <table className="oc-table" aria-label="Товары, переданные перевозчику">
            <thead><tr>
              <th>Артикул / наименование</th><th>HS / страна</th><th className="oc-num">Нетто, г</th>
              <th className="oc-num">Шт.</th><th className="oc-num">Цена, USD</th><th className="oc-num">Сумма, USD</th>
            </tr></thead>
            <tbody>{goods.items.map((row, i) => <tr key={i}>
              <td><b>{row.sku || row.part}</b><small>{row.description}</small></td>
              <td data-label="HS / страна">{row.hs}<small>{row.origin}</small></td>
              <td className="oc-num" data-label="Нетто, г">{row.grams}</td>
              <td className="oc-num" data-label="Шт.">{row.qty}</td>
              <td className="oc-num" data-label="Цена, USD">{unitPrice.format(Number(row.unit_usd))}</td>
              <td className="oc-num" data-label="Сумма, USD"><b>{moneyFormat.format(row.cents / 100)}</b>
                {row.rounding_cents ? <small>{adjustmentText(row.rounding_cents)}</small> : null}
              </td>
            </tr>)}</tbody>
            <tfoot><tr>
              <td colSpan={2}>Всего позиций · {goods.items.length}</td>
              <td className="oc-num">{goods.items.reduce((sum, item) => sum + item.grams, 0)}</td>
              <td className="oc-num">{goods.items.reduce((sum, item) => sum + item.qty, 0)}</td>
              <td colSpan={2} className="oc-num">{usd(goods.total_cents)}</td>
            </tr></tfoot>
          </table>
        </div>
        <p>Доставка в Customs value не входит. Поправка за округление уже учтена в сумме строки.
          {doc.carrier === "ems" && " В EMS передана сумма каждой строки."}</p>
      </div>
    </Modal>}
  </>;
}

function ShippingReceipts({ receipts, open }: {
  receipts: ShippingReceipt[]; open: (panel: ShippingPanel) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const historyId = useId();
  const active = !receipts[0].archived;
  const previous = active ? receipts.slice(1) : receipts;
  const renderReceipt = (doc: ShippingReceipt) => {
    const fedex = doc.carrier === "fedex";
    const carrier = fedex ? "FedEx" : "EMS";
    const name = !fedex && doc.tracking.startsWith("UP") ? "EMS Premium" : carrier;
    const base = "/api/" + doc.carrier + "/documents/" + doc.id;
    const isFirst = receipts.find(d => d.carrier === doc.carrier) === doc;
    return (
      <article className="oc-receipt" key={doc.id} aria-label={name + " · " + doc.tracking}>
        <div className="oc-receipt-head">
          <strong>{name}</strong>
          <time dateTime={doc.created}>{issuedAt.format(new Date(doc.created))}</time>
          {isFirst && <button className="oc-receipt-more" type="button" aria-label={"Документы " + carrier}
            title={"Документы " + carrier + " и параметры печати"} onClick={() => open({ carrier: doc.carrier })}>
            <Ellipsis size={17} aria-hidden />
          </button>}
        </div>
        <div className="oc-receipt-track">
          <TrackingNumber value={doc.tracking} delivery={doc.delivery} showUnavailable />
        </div>
        {doc.archived && <small>{doc.archived === "cancelled" ? "Отменена только в ERP" : "Заменена при перевыпуске"}</small>}
        {doc.package_summary && <small>{doc.package_summary}</small>}
        <div className="oc-receipt-fee">
          {Object.entries(doc.fees).map(([code, value]) => <span key={code}>{receiptPrice(code, value)}</span>)}
          {!Object.keys(doc.fees).length && <small>Тариф не сохранён</small>}
        </div>
        <DeclaredGoods doc={doc} carrier={name} />
        <div className="oc-receipt-files">
          {!fedex && doc.has_postage_free_label && <a className="oc-postage-free" download
            href={emsLabelUrl(doc.id, true)} title={postageFreeTitle + " · " + doc.tracking}>
            <Download size={13} aria-hidden />{postageFreeTitle}
          </a>}
          <a download href={fedex ? base + "/label.pdf" : emsLabelUrl(doc.id, doc.has_postage_free_label ? false : undefined)}
            title={(fedex ? "Скачать квитанцию PDF" : postageTitle) + " · " + doc.tracking}>
            <Download size={13} aria-hidden />{fedex ? "Квитанция" : postageTitle}
          </a>
          {doc.has_invoice && <a download href={base + "/invoice.pdf"}
            title={"Скачать инвойс PDF · " + doc.tracking}>
            <Download size={13} aria-hidden />Инвойс
          </a>}
        </div>
      </article>
    );
  };
  return <div className="oc-receipts">
    {active && renderReceipt(receipts[0])}
    {!!previous.length && <>
      <button type="button" className="oc-receipts-toggle" aria-controls={historyId} aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}>
        <ChevronDown size={15} aria-hidden />{expanded ? "Свернуть историю" : "Все квитанции · " + receipts.length}
      </button>
      <div id={historyId} hidden={!expanded}>{expanded && previous.map(renderReceipt)}</div>
    </>}
  </div>;
}

function OrderDetails({ order: o, source }: { order: Detail; source: ShipmentOrder }) {
  const [panel, setPanel] = useState<ShippingPanel>();
  const [selectedRate, setSelectedRate] = useState<Rate>();
  const [draft, setDraft] = useState<Packing>();
  const packing = draft ?? {
    packaging_type: o.packaging_type, gross: Math.round(Number(o.weight_kg) * 1000),
    length: Number(o.length), width: Number(o.width), height: Number(o.height),
  };
  const client = useQueryClient();
  const quote = useMutation({
    mutationFn: async () => {
      const estimate = await api<Estimate>(endpoint + "/" + o.id + "/delivery", "POST", draft);
      return { ...estimate, options: [...estimate.options].sort(compareRates) };
    },
    retry: false, gcTime: 0,
    onSuccess: data => {
      setSelectedRate(data.options.find(canIssue));
      client.setQueryData(["onec-order", o.id], data.order);
    },
  });
  const changePacking = (value?: Packing) => {
    setDraft(value);
    quote.reset();
    setSelectedRate(undefined);
  };
  if (panel) {
    const shipment = { ...source, packing: draft, changePacking };
    const back = () => setPanel(undefined);
    return panel.carrier === "ems"
      ? <Ems admin={false} invoiceId={o.id} source={shipment} editHs={panel.editHs} selectedService={panel.service}
          historyOnly={!panel.service && !panel.editHs} back={back} />
      : <Fedex id={o.id} source={shipment} service={panel.service} back={back} />;
  }
  const r = o.recipient;
  const extras = o.extra_received ?? [];
  const known = o.receipt_status === "ok";
  const money = (s: string) => moneyFormat.format(Number(s));
  const address = [r.postal, o.country_name || o.country, r.region, r.city, r.street].filter(Boolean).join(", ");
  return (
    <div className="oc-detail">
      {source.error && <Alert color="orange" role="alert">
        Показаны предыдущие данные. {source.error.message}
        <Button size="xs" ml="sm" loading={source.refreshing} onClick={source.refresh}>Повторить</Button>
      </Alert>}
      <div className="oc-summary">
        <div>
          <div className="oc-client-links">
            <strong>{display(o.client)}</strong>
            <OrderLinks links={o.linked_dialogs} />
          </div>
          <span>{[o.client_code, o.project, o.status].filter(Boolean).join(" · ")}</span>
        </div>
        <div className="oc-grand"><span>Итого</span><strong>{total(o)}</strong></div>
        <OrderSupplement orderId={o.id} number={o.number} refresh={source.refresh} />
      </div>
      <div className="oc-packing">
        <div>
          <PackageFields value={packing} types={o.packaging_types} context="quote"
            disabled={quote.isPending} change={changePacking} />
          <small>Параметры посылки попадут в 1С только вместе с трек-номером.</small>
          {draft && <Button variant="subtle" color="teal.9" size="compact-xs" disabled={quote.isPending}
            onClick={() => changePacking()}>Вернуть данные 1С</Button>}
        </div>
        <Button size="sm" variant="default" leftSection={<Calculator size={17} />}
          disabled={!!checkPackage(packing, o.packaging_types, "quote").error}
          loading={quote.isPending} onClick={() => quote.mutate()}>
          {quote.isSuccess || quote.isError ? "Повторить расчёт" : "Рассчитать доставку"}
        </Button>
      </div>
      {quote.isPending && <div role="status" className="oc-calculating">
        <Loader size="xs" /> Обновляем заказ из 1С и запрашиваем тарифы FedEx, EMS и EMS Premium…
      </div>}
      {quote.isError && <Alert role="alert" color="orange" mt="sm">{quote.error.message}</Alert>}
      {quote.data && <EstimateTable estimate={quote.data} selected={selectedRate} onSelect={setSelectedRate}
        onIssue={service => setPanel(service === "31" || service === "32"
          ? { carrier: "ems", service } : { carrier: "fedex", service })} />}
      <div className="oc-sections">
        <section>
          <h3>Накладная 1С</h3>
          <dl>
            <dt>Номер</dt><dd>{o.number}</dd>
            <dt>Дата</dt><dd>{day(o.date)} · {time(o.date)}</dd>
            <dt>Канал продаж</dt><dd>{display(o.project)}</dd>
            <dt>Заказ в канале</dt><dd>{display(o.channel)}</dd>
            <dt>Статус</dt><dd>{display(o.status)}<PurchaseStatus data={o.procurement} /></dd>
            <dt>Документ</dt><dd>{o.posted ? "Проведён" : "Не проведён"}{o.closed && " · Закрыт"}</dd>
            <dt>PayPal</dt><dd>{display(o.payment)}</dd>
            {(o.supplement_status || Number(o.supplement_amount) > 0) && <>
              <dt>Счёт на доплату</dt><dd>{[
                Number(o.supplement_amount) > 0 && money(o.supplement_amount!) + " USD",
                o.supplement_status,
              ].filter(Boolean).join(" · ")}</dd>
            </>}
          </dl>
        </section>
        <section>
          <h3>Получатель</h3>
          <dl>
            <dt>Имя</dt><dd>{display(r.name)}</dd>
            <dt>Компания</dt><dd>{display(o.company)}</dd>
            <dt>Телефон</dt><dd>{display(r.phone)}</dd>
            <dt>Email</dt><dd>{display(r.email)}</dd>
            <dt>Адрес</dt><dd>{display(address)}</dd>
          </dl>
        </section>
        <section>
          <h3>Доставка</h3>
          {!!o.shipping_receipts?.length && <ShippingReceipts receipts={o.shipping_receipts} open={setPanel} />}
          <dl>
            {!o.shipping_receipts?.length && <>
              <dt>Перевозчик</dt><dd>{display(o.carrier)}</dd>
              {(o.latest_tracking || o.tracking) && <><dt>Трек-номер</dt><dd>
                <TrackingNumber value={o.latest_tracking || o.tracking}
                  delivery={o.latest_tracking ? o.latest_delivery : o.delivery} />
              </dd></>}
            </>}
            <dt>Страна</dt><dd>{country(o)}</dd>
            <dt>Вес, кг</dt><dd>{measure(o.weight_kg)}</dd>
            {o.fedex_packaging ? <>
              <dt>Упаковка FedEx</dt><dd>{o.fedex_packaging.name} · из 1С
                {o.fedex_packaging.sizes &&
                  <small>Внутренние размеры по справочнику FedEx · {o.fedex_packaging.sizes}</small>}</dd>
            </> : null}
            <dt>Д × Ш × В, см</dt><dd>{[o.length, o.width, o.height].map(measure).join(" × ")}</dd>
          </dl>
        </section>
      </div>
      <h3>Товары · {o.items.length + extras.length}</h3>
      {!known && <p className="oc-receipt-note" role="status">
        {o.receipt_status === "forbidden" ? "В 1С нет прав на чтение регистра «СборкаЗаказа»."
          : o.receipt_status === "unavailable" ? "1С не вернула данные регистра «СборкаЗаказа»."
          : "Для отображения полученных позиций обновите расширение «Коравто» в 1С."}
      </p>}
      <div className="oc-items">
        <table className="oc-table">
          <thead><tr>
            <th>Артикул / тип</th><th>Наименование</th><th>Код HS / страна</th>
            <th className="oc-num">Вес, кг</th><th className="oc-num">Заказано</th>
            <th className="oc-num">ПОЛУЧЕНО</th>
            <th className="oc-num">Цена</th><th className="oc-num">Сумма</th>
          </tr></thead>
          <tbody>
            {o.items.map((item, index) => {
              const received = known && item.received_qty != null ? Number(item.received_qty) : null;
              const complete = received !== null && received > 0 && received === Number(item.qty);
              return (
              <tr key={index} className={[complete && "oc-complete", item.ems_rejected_hs && "ems-hs-rejected"].filter(Boolean).join(" ")}>
                <td><b>{display(item.part)}</b><small>{[item.kind, item.kind_name].filter(Boolean).join(" · ")}</small></td>
                <td>{display(item.description)}</td>
                <td>{display(item.hs)}<small>{item.origin}</small>
                  {item.ems_rejected_hs && <button type="button" className="oc-hs-edit"
                    onClick={() => setPanel({ carrier: "ems", editHs: { index, part: item.part.trim() } })}>
                    EMS отклонила {item.ems_rejected_hs} · Изменить
                  </button>}
                </td>
                <td className="oc-num">{measure(item.weight_kg)}</td>
                <td className="oc-num">{numberFormat.format(Number(item.qty))}</td>
                <td className="oc-num oc-received" title={complete ? "Получено полностью" : undefined}>
                  {received === null ? "—" : numberFormat.format(received)}
                </td>
                <td className="oc-num">{money(item.price)}</td>
                <td className="oc-num"><b>{money(item.amount)}</b></td>
              </tr>
              );
            })}
            {extras.map((item, index) => (
              <tr className="oc-extra" key={"extra-" + index}>
                <td><b>{display(item.part)}</b><small>{item.kind}</small></td>
                <td>{display(item.description)}<small>Получено вне заказа</small></td>
                <td>—</td><td className="oc-num">—</td><td className="oc-num">0</td>
                <td className="oc-num oc-received">{numberFormat.format(Number(item.received_qty))}</td>
                <td className="oc-num">—</td><td className="oc-num">—</td>
              </tr>
            ))}
          </tbody>
        </table>
        {!o.items.length && !extras.length && <div className="oc-empty">В накладной нет товаров</div>}
      </div>
      <div className="oc-bottom">
        <div className="oc-notes">
          {o.client_comment && <><h3>Комментарий клиента</h3><p>{o.client_comment}</p></>}
          {o.comment && <><h3>Комментарий 1С</h3><p>{o.comment}</p></>}
          {o.returns && <Alert color="orange">В накладной есть возвраты товаров.</Alert>}
        </div>
        <dl className="oc-totals">
          <dt>Доставка</dt><dd>{money(o.shipping)}</dd>
          <dt>Скидка</dt><dd>{money(o.discount)}</dd>
          <dt>Доплаты</dt><dd>{money(o.extra)}</dd>
          <dt>Возвраты</dt><dd>{money(o.refunded)}</dd>
          <dt>Итого по 1С</dt><dd>{total(o)}</dd>
        </dl>
      </div>
    </div>
  );
}

function OrderCard({ id }: { id: string }) {
  const client = useQueryClient();
  const detail = useQuery({
    queryKey: ["onec-order", id],
    queryFn: () => api<Detail>(endpoint + "/" + id),
    retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
  if (detail.isLoadingError) return (
    <Alert color="red">{detail.error.message}
      <Button display="block" mt="sm" size="xs" onClick={() => void detail.refetch()}>Повторить</Button>
    </Alert>
  );
  if (!detail.data) return <div className="oc-empty"><Loader size="sm" /> Загружаем заказ из 1С…</div>;
  return <OrderDetails key={id} order={detail.data} source={{
    status: detail.data.status, refreshing: detail.isFetching, error: detail.error,
    refresh: () => {
      void detail.refetch();
      void client.invalidateQueries({ queryKey: ["onec-orders"] });
    },
  }} />;
}


type InvoiceMatch = Pick<Order, "id" | "number" | "channel" | "project" | "date" | "country">;

export function orderUuid(value?: string | null) {
  return value?.match(/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i)?.[0];
}

function DialogInvoice({ order }: { order: DialogOrder }) {
  const [picked, setPicked] = useState<string>();
  const number = order.number_1c?.trim() || order.number.trim();
  const id = orderUuid(order.order_id);
  const search = useQuery({
    queryKey: ["dialog-invoice", number],
    queryFn: () => api<{ invoices: InvoiceMatch[] }>("/api/ems/search", "POST", { number }),
    enabled: !id && !!number,
    retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
  if (id || picked) return <OrderCard id={(id || picked)!} />;
  if (search.isError) return (
    <Alert color="red">{search.error.message}
      <Button display="block" mt="sm" size="xs" onClick={() => void search.refetch()}>Повторить</Button>
    </Alert>
  );
  if (number && !search.data) return <div className="oc-empty"><Loader size="sm" /> Ищем накладную в 1С…</div>;
  // 1C returns the first 21 matches. Never silently choose the first invoice.
  const rows = search.data?.invoices ?? [];
  const matches = rows.filter(row => {
    if (!order.number_1c?.trim()) return row.number === number || row.channel === number;
    return row.number === number &&
      (!order.sales_channel_number || row.channel === order.sales_channel_number.trim()) &&
      (!order.project || row.project === order.project.trim());
  });
  if (matches.length === 1 && rows.length < 21) return <OrderCard id={matches[0].id} />;
  if (!matches.length) return (
    <Alert color="orange">Накладная не найдена. Проверьте номер и обновите данные клиента из 1С.</Alert>
  );
  return (
    <div className="oc-detail">
      <h3>Выберите накладную</h3>
      {rows.length === 21 && <Alert color="orange">Показаны только первые совпадения. Уточните номер 1С.</Alert>}
      {matches.map(m => (
        <button key={m.id} type="button" className="oc-match" onClick={() => setPicked(m.id)}>
          <b>{m.channel || m.number} · № 1С {m.number}</b>
          <span>{[day(m.date), m.project, m.country].filter(Boolean).join(" · ")}</span>
        </button>
      ))}
    </div>
  );
}

export function DialogOrderDrawer({ order, onClose, backLabel = "К диалогу" }: {
  order: DialogOrder; onClose: () => void; backLabel?: string;
}) {
  return (
    <Drawer opened position="right" onClose={onClose} size="min(1080px, 100vw)"
      closeButtonProps={{ "aria-label": "Закрыть заказ" }}
      title={<Group gap="sm">
        <Button size="xs" variant="light" color="teal" leftSection={<ArrowLeft size={15} />} onClick={onClose}>
          {backLabel}
        </Button>
        <b>Заказ {order.number}</b>
      </Group>}>
      <DialogInvoice order={order} />
    </Drawer>
  );
}

type ListPosition = {
  page: number; size: number; input: string; search: string;
  filters: Filters; sorting: Sorting; expanded: boolean; scroll: number; left: number;
  userId: string; selectedId?: string;
};

export function OnecOrders({ userId }: { userId: string }) {
  const saved: ListPosition | undefined = history.state?.orderList?.userId === userId
    ? history.state.orderList : undefined;
  const [page, setPage] = useState(saved?.page ?? 1);
  const [size, setSize] = useState(saved?.size ?? 25);
  const [input, setInput] = useState(saved?.input ?? "");
  const [search, setSearch] = useState(saved?.search ?? "");
  const [selectedId, setSelectedId] = useState(saved?.selectedId);
  const [filters, setFilters] = useState<Filters>(saved?.filters ?? clearFilters);
  const [sorting, setSorting] = useState<Sorting>(saved?.sorting ?? newest);
  const [choices, setChoices] = useState<Choices>({ projects: [], countries: [], statuses: [] });
  const [expanded, setExpanded] = useState(saved?.expanded ?? false);
  const scroll = useRef<HTMLDivElement>(null);
  const reload = useReloadPosition(userId, "order-scroll", () => ({
    scroll: scroll.current?.scrollTop ?? 0, left: scroll.current?.scrollLeft ?? 0,
  }));
  const restore = useRef(reload ?? saved);
  // Keep each tab's position on its own history entry. Re-fetch the selected
  // order by ID, never persist the customer's order or a shipment form.
  const remember = useCallback(() => {
    if (location.pathname !== "/orders") return;
    const orderList: ListPosition = {
      userId, page, size, input, search, filters, sorting, expanded, selectedId,
      scroll: restore.current?.scroll ?? scroll.current?.scrollTop ?? 0,
      left: restore.current?.left ?? scroll.current?.scrollLeft ?? 0,
    };
    history.replaceState({ ...history.state, orderList }, "");
  }, [userId, page, size, input, search, filters, sorting, expanded, selectedId]);
  const invalidRange = !!(filters.date_from && filters.date_to && filters.date_from > filters.date_to);
  const activeCount = Number(!!(filters.date_from || filters.date_to)) +
    [filters.project, filters.country, filters.status].filter(v => v !== null).length;
  const filtered = !!search || activeCount > 0;
  const defaultSort = sorting.key === newest.key && sorting.direction === newest.direction;
  const changeFilters = (patch: Partial<Filters>) => {
    setFilters(current => ({ ...current, ...patch }));
    setPage(1);
  };
  const sortBy = (key: SortKey) => {
    setSorting(prev => ({
      key,
      direction: prev.key === key ? (prev.direction === "asc" ? "desc" : "asc")
        : (key === "amount" || key === "date" ? "desc" : "asc"),
    }));
    setPage(1);
  };
  const SortArrow = sorting.direction === "asc" ? ArrowUp : ArrowDown;
  const params = new URLSearchParams({ page: String(page), page_size: String(size) });
  if (search) params.set("q", search);
  if (filters.date_from) params.set("date_from", filters.date_from);
  if (filters.date_to) params.set("date_to", filters.date_to);
  for (const key of ["project", "country", "status"] as const) {
    const value = filters[key];
    if (value !== null) params.set(key, value);
  }
  params.set("procurement", "1");
  params.set("sort", sorting.key);
  params.set("direction", sorting.direction);
  const query = params.toString();
  const { data, isFetching, error, refetch } = useQuery({
    queryKey: ["onec-orders", query],
    queryFn: () => api<OrderPage>(endpoint + "?" + query),
    enabled: !invalidRange,
    retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
  const selected = data?.orders.find(row => row.id === selectedId);
  useEffect(() => {
    if (data?.filters) setChoices(data.filters);
  }, [data]);
  useLayoutEffect(() => {
    const list = scroll.current;
    if (list && restore.current) {
      list.scrollTop = restore.current.scroll;
      list.scrollLeft = restore.current.left;
      restore.current = undefined;
    }
    remember();
    let timer: number | undefined;
    const onScroll = () => {
      clearTimeout(timer);
      timer = window.setTimeout(remember, 150);
    };
    list?.addEventListener("scroll", onScroll);
    return () => {
      clearTimeout(timer);
      list?.removeEventListener("scroll", onScroll);
    };
  }, [data, remember]);
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / size));
  useEffect(() => {
    if (data && page > pages) setPage(pages);
  }, [page, pages, data]);
  const start = (page - 1) * size;
  const resetSearch = () => { setInput(""); setSearch(""); setPage(1); };
  const reset = () => { resetSearch(); setFilters(clearFilters); setSorting(newest); };
  return (
    <section className="oc-list surface" aria-label="Заказы из 1С">
      <div className="oc-toolbar">
        <form onSubmit={(event) => {
          event.preventDefault();
          if (!invalidRange && page === 1 && search === input.trim()) void refetch();
          setPage(1);
          setSearch(input.trim());
        }}>
          <TextInput size="sm" placeholder="Заказ, трек-номер, клиент или код"
            title="Номер заказа или накладной, трек-номер или его часть, имя или код клиента" aria-label="Поиск заказов"
            maxLength={100} value={input} onChange={(e) => setInput(e.currentTarget.value)}
            leftSection={<Search size={16} />}
            rightSection={(input || search) && <ActionIcon variant="subtle" color="gray" aria-label="Сбросить поиск" onClick={resetSearch}><X size={15} /></ActionIcon>}
          />
          <Button size="sm" type="submit" color="teal">Найти</Button>
        </form>
        <Group gap={8}>
          <Button className="oc-toggle" size="xs" variant={activeCount ? "light" : "default"}
            aria-expanded={expanded} aria-controls="oc-filters" leftSection={<ListFilter size={15} />}
            onClick={() => setExpanded(!expanded)}>Фильтры{activeCount ? " · " + activeCount : ""}</Button>
          <Button variant="subtle" color="gray" size="xs" leftSection={<RotateCcw size={14} />}
            disabled={!filtered && !input && defaultSort} onClick={reset}>Сбросить всё</Button>
          <Button variant="default" size="xs" leftSection={<RefreshCw size={14} />}
            disabled={invalidRange} loading={isFetching} onClick={() => void refetch()}>Обновить</Button>
        </Group>
      </div>
      <div id="oc-filters" className={"oc-filters" + (expanded ? " oc-expanded" : "")}>
        <TextInput type="date" label="Период с" size="xs" value={filters.date_from}
          onChange={e => changeFilters({date_from: e.currentTarget.value})} />
        <TextInput type="date" label="По" size="xs" value={filters.date_to}
          onChange={e => changeFilters({date_to: e.currentTarget.value})} />
        <OrderChoice label="Канал продаж" options={choices.projects} value={filters.project}
          onChange={project => changeFilters({project})} />
        <OrderChoice label="Страна" options={choices.countries} value={filters.country}
          onChange={country => changeFilters({country})} />
        <OrderChoice label="Статус заказа" options={choices.statuses} value={filters.status}
          onChange={status => changeFilters({status})} />
      </div>
      <div className="oc-mobile-sort">
        <NativeSelect aria-label="Сортировка" size="xs" data={sortOptions} value={sorting.key}
          onChange={e => sortBy(e.currentTarget.value as SortKey)} />
        <Button size="xs" variant="light" leftSection={<SortArrow size={14} />} onClick={() => sortBy(sorting.key)}>
          {sorting.direction === "asc" ? "По возрастанию" : "По убыванию"}
        </Button>
      </div>
      {invalidRange && <Alert role="alert" color="orange" m="sm">Дата начала позже даты окончания.</Alert>}
      {error && <Alert role="alert" color="orange" m="sm">{error.message}</Alert>}
      {!data && isFetching && <div className="oc-empty"><Loader size="sm" /> Загружаем заказы из 1С…</div>}
      {data && <>
        <div className="oc-scroll" key={query} ref={scroll}>
          <table className="oc-table oc-register" aria-label="Список заказов">
            <thead><tr>
              {columns.map(keys => (
                <th key={keys[0]} scope="col" className={keys[0] === "amount" ? "oc-num" : ""}
                  aria-sort={keys.includes(sorting.key)
                    ? (sorting.direction === "asc" ? "ascending" : "descending") : undefined}>
                  <span className="oc-sort-group">
                    {keys.map(key => (
                      <button key={key} type="button" className={"oc-sort" + (sorting.key === key ? " oc-sorted" : "")}
                        title={"Сортировать по полю «" + sortLabels[key] + "»"}
                        aria-label={"Сортировать по полю «" + sortLabels[key] + "»"}
                        onClick={() => sortBy(key)}>
                        {shortLabels[key] || sortLabels[key]}
                        {sorting.key === key ? <SortArrow size={14} /> : <ArrowUpDown size={12} />}
                      </button>
                    ))}
                  </span>
                </th>
              ))}
              <th aria-label="Открыть" />
            </tr></thead>
            <tbody>{data.orders.map((o) => (
              <tr key={o.id} onClick={() => setSelectedId(o.id)}>
                <td>
                  <div className="oc-order-cell">
                    <div>
                      <button className="oc-open" type="button" aria-label={"Открыть заказ " + orderNumber(o) + ", " + o.number}
                        onClick={(e) => { e.stopPropagation(); setSelectedId(o.id); }}>{orderNumber(o)}</button>
                      {o.channel && o.channel !== o.number && <small>{o.number}</small>}
                    </div>
                    {!!o.linked_dialogs?.length && <div onClickCapture={remember}>
                      <OrderLinks links={o.linked_dialogs} />
                    </div>}
                  </div>
                </td>
                <td>{day(o.date)}<small>{time(o.date)}</small></td>
                <td><b>{display(o.client)}</b><small>{o.client_code}</small></td>
                <td className="oc-num"><b>{total(o)}</b></td>
                <td>{display(o.project)}</td>
                <td>{country(o)}</td>
                <td>
                  {o.status ? <span className="oc-status">{o.status}</span> : "—"}
                  <PurchaseStatus data={o.procurement} compact />
                  {(o.latest_tracking || o.tracking) && (
                    <small className="oc-track">
                      <TrackingNumber statusOnly value={o.latest_tracking || o.tracking}
                        delivery={o.latest_tracking ? o.latest_delivery : o.delivery} />
                    </small>
                  )}
                  {o.latest_tracking && <LatestReceiptFee fees={o.latest_fees} />}
                </td>
                <td><ChevronRight size={15} aria-hidden /></td>
              </tr>
            ))}</tbody>
          </table>
          {!data.orders.length && !error && <div className="oc-empty">
            {filtered ? "Нет заказов по выбранным условиям" : "В 1С нет доступных заказов"}
            {filtered && <Button variant="subtle" size="xs" onClick={reset}>Показать все заказы</Button>}
          </div>}
        </div>
        <div className="oc-pager">
          <span aria-live="polite">{data.orders.length ? (start + 1) + "–" + (start + data.orders.length) : "0"} из {numberFormat.format(data.total)}</span>
          {pages > 1 && <Pagination value={page} total={pages} onChange={setPage} size="sm" color="teal" siblings={1} />}
          <label>На странице
            <NativeSelect aria-label="Заказов на странице" size="xs" value={String(size)} data={["25", "50", "100"]}
              onChange={(e) => { setPage(1); setSize(Number(e.currentTarget.value)); }} />
          </label>
        </div>
      </>}
      <Drawer opened={!!selectedId} position="right" onClose={() => setSelectedId(undefined)}
        title={<b>Заказ {selected && orderNumber(selected)}</b>} size="min(1080px, 100vw)"
        closeButtonProps={{ "aria-label": "Закрыть заказ" }}>
        {selectedId && <OrderCard key={selectedId} id={selectedId} />}
      </Drawer>
    </section>
  );
}
