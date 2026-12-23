import { useState } from "react";
import {
  Alert, Badge, Button, Checkbox, Group, Loader, NativeSelect, Radio, Stack, Text,
} from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, PackageCheck } from "lucide-react";
import { api } from "./api";
import { TrackingNumber, type Delivery } from "./TrackingNumber";
import {
  checkGoods, countryText, customsDeclaration, customsPending, InvoiceLines, shippingItems, sourceLines, usd,
  type Address, type Line, type ProductIds, type Sender,
  AmountSummary, CarrierWarning, useInvoiceShipping, type InvoiceTotals, type AmountMode, type Valuation,
} from "./ShippingFields";
import "./ems.css";
import { ShipmentBar, ShipmentDialog, ShipmentForm, useShipmentHistory, type ShipmentOrder } from "./ShipmentForm";

type Parcel = {
  country: string; recipient: Address; tax_id: string; items: Line[];
  length: number; width: number; height: number; gross: number;
};
export type FedexPackaging = { code: string; name: string; sizes: string };
const hasMeasurements = (p: Parcel) => !!(p.length || p.width || p.height);
type Order = {
  packaging?: FedexPackaging;
  invoice_number: string; invoice_date: string;
  product_ids: ProductIds;
  valuation?: Valuation;
  invoice_totals?: InvoiceTotals;
  manual_invoice?: { signature: boolean; letterhead: boolean } | null;
  id: string; number: string; channel: string; carrier: string; revision: string;
  carrier_mismatch: boolean;
  sender: Sender & { registration: string }; parcel: Parcel; suggested: boolean; blocked: string[];
  services: Record<string, string>; current_tracking: string;
  current_delivery?: Delivery | null;
  shipment_purposes: Record<string, string>;
};
type Doc = {
  id: string; tracking: string; state: string; created: string; has_invoice: boolean;
  delivery?: Delivery | null;
  service: string; duties: string; invoice: string; warning: string; onec_sync: string; reference: string;
};
const path = "/api/fedex/documents/";
const state: Record<string, string> = {
  ready: "Действует", saving: "Сохранено в ERP", cancelled: "Отменено",
  requesting: "Запрошено", uncertain: "Сверить с FedEx", rejected: "Отклонено",
};

function InvoiceHint({ order }: { order: Order }) {
  const rule = order.manual_invoice;
  if (!rule) return null;
  return <Alert color="blue" title={countryText(order.parcel.country) + " · Manual Invoice"}>
    Для этой страны FedEx не создаёт инвойс. Приложите к посылке бумажный инвойс отправителя.
    <Text size="sm" fw={600} mt={4}>
      {rule.letterhead ? "Фирменный бланк обязателен." : "Фирменный бланк необязателен."}{" "}
      {rule.signature ? "Нужна подпись отправителя." : "Подпись отправителя необязательна."}
    </Text>
  </Alert>;
}

function Confirm({ order, parcel, service, previous, close, issue, amountMode }: {
  service: string;
  amountMode?: AmountMode;
  order: Order; parcel: Parcel; previous?: Doc; close: () => void;
  issue: (params: object) => void;
}) {
  const [purpose, setPurpose] = useState("SAMPLE");
  const [duties, setDuties] = useState("DAP");
  const [invoiceChoice, setInvoice] = useState("");
  const invoice = order.manual_invoice ? "MANUAL" : invoiceChoice;
  const [agreed, setAgreed] = useState(false);
  const shipping = useInvoiceShipping(order.invoice_totals, amountMode, parcel.items);
  const mismatch = order.current_tracking !== (previous?.tracking || "");
  const needsEmail = duties === "DAP" && !parcel.recipient.email.trim();
  return <ShipmentDialog title={(previous ? "Перевыпуск" : "Выпуск") + " квитанции FedEx"} close={close}
    submit={
        <Button color="teal.8" disabled={!service || !duties || !invoice || !agreed || needsEmail || shipping.blocked}
          onClick={() => issue({
            service, duties, invoice, shipment_purpose: purpose,
            parcel: { ...parcel, items: shippingItems(parcel.items) },
            customs: customsDeclaration(parcel.items),
            revision: order.revision, confirm: true, amount_mode: amountMode,
            include_shipping: shipping.included,
            confirm_mismatch: mismatch, reissue_of: previous?.id, confirm_reissue: !!previous,
          })}>Получить трек FedEx</Button>
    }>
      <Text size="sm">Тариф · <b>{order.services[service]}</b></Text>
      <Text size="sm">Заказ {order.channel || order.number} · {parcel.recipient.name} · {countryText(parcel.country)}
        <br />1 место · {parcel.gross} г · {parcel.items.length} поз. · Customs value <b>{usd(parcel.items.reduce((v, i) => v + i.cents, 0))}</b>
        {order.packaging && <><br />Упаковка · {hasMeasurements(parcel)
          ? `Своя, ${parcel.length} × ${parcel.width} × ${parcel.height} см` : order.packaging.name}</>}
      </Text>
      <Text size="sm">Инвойс <b>{order.invoice_number}</b> · {order.invoice_date} (Корея)
        {duties && <> · Incoterms <b>{duties}</b></>}
      </Text>
      <AmountSummary info={order.valuation} mode={amountMode} />
      <CarrierWarning invoice={order} service="FedEx" />
      <NativeSelect label="Цель отправления" value={purpose}
        description={purpose === "SAMPLE" ? "Если товар продан, выберите SOLD — Продажа." : undefined}
        onChange={e => setPurpose(e.currentTarget.value)}
        data={Object.entries(order.shipment_purposes).map(([value, title]) =>
          ({ value, label: `${value} — ${title}` }))} />
      <Radio.Group label="Кто оплачивает пошлины и налоги?" value={duties} onChange={setDuties}>
        <Group gap="md" mt={6}>
          <Radio value="DDP" label="DDP — отправитель" />
          <Radio value="DAP" label="DAP — получатель" />
        </Group>
      </Radio.Group>
      {needsEmail && <Alert color="orange">Для DAP вернитесь к форме и укажите email получателя.</Alert>}
      <Radio.Group label="Как оформить коммерческий инвойс?" value={invoice} onChange={setInvoice}>
        <Stack gap="xs" mt="xs">
          <Radio value="ETD" disabled={!!order.manual_invoice}
            label="ETD — FedEx создаст и отправит электронный инвойс" />
          <Radio value="MANUAL" label="Manual Invoice — приложим свой инвойс вручную" />
        </Stack>
      </Radio.Group>
      <InvoiceHint order={order} />
      {shipping.control}
      <Text size="sm" c="dimmed">Доставку оплачивает отправитель. Сведения о товарах и HS-коды будут
        переданы FedEx при любом варианте инвойса.</Text>
      {previous && <Alert color="orange">У квитанции <TrackingNumber value={previous.tracking} delivery={previous.delivery} /> появится пометка «Отменено»
        только в ERP. У FedEx прежняя отправка останется действующей.</Alert>}
      {mismatch && <Alert color="orange">Трек в 1С ({order.current_tracking
        ? <TrackingNumber value={order.current_tracking} delivery={order.current_delivery} />
        : "не заполнен"}) отличается от истории ERP.
        Проверьте накладную перед заменой. Прежняя отправка не отменится у перевозчика.</Alert>}
      <Checkbox checked={agreed} onChange={e => setAgreed(e.currentTarget.checked)}
        label={previous || mismatch ? "Подтверждаю выпуск нового трека и обновление заказа в ERP и 1С"
          : "Подтверждаю реальную регистрацию отправления в FedEx"} />
  </ShipmentDialog>;
}

export function Fedex({ id, service, back, source }: {
  id: string; service?: string; back: () => void; source: ShipmentOrder;
}) {
  const queries = useQueryClient();
  const url = "/api/fedex/invoices/" + id;
  const [changes, setChanges] = useState<{ parcel: Parcel; amountMode?: AmountMode; target?: string }>();
  const [confirm, setConfirm] = useState(false);
  const [revision, setRevision] = useState("");
  const options = { retry: false, gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false };
  const order = useQuery({ ...options, queryKey: ["fedex-invoice", id], enabled: !!service,
    queryFn: async () => {
      const o = await api<Order>(url);
      if (o.id !== id) throw new Error("Проверьте номер накладной.");
      return { ...o, parcel: { ...o.parcel, items: sourceLines(o.parcel.items, o.product_ids) } };
    } });
  const history = useQuery({ ...options, queryKey: ["fedex-documents", id],
    queryFn: () => api<Doc[]>(url + "/documents") });
  const docs = history.data ?? [];
  const previous = docs.find(d => d.state === "ready" || d.state === "saving");
  const waiting = docs.some(d => ["requesting", "uncertain"].includes(d.state));
  const view = useShipmentHistory(waiting || previous?.state === "saving" || previous?.onec_sync === "pending");
  const action = useMutation({
    mutationFn: ({ route, body }: { route: string; body?: object }) => api<Doc>(route, "POST", body),
    retry: false, gcTime: 0,
    onSettled: async (result) => {
      const issued = result && ["ready", "saving"].includes(result.state);
      if (issued) {
        setChanges(undefined);
        void queries.invalidateQueries({ queryKey: ["onec-order", id] });
        void queries.invalidateQueries({ queryKey: ["onec-orders"] });
      }
      await Promise.all([history.refetch(), issued && order.refetch()]);
      view.reveal();
    },
  });
  const o = service ? order.data : undefined;
  const serviceName = o && service ? o.services[service] : undefined;
  const edits = revision === o?.revision ? changes : undefined;
  const p = edits?.parcel ?? o?.parcel;
  const partial = !!(o?.packaging && p && hasMeasurements(p) && !(p.length && p.width && p.height));
  const busy = action.isPending || order.isFetching || history.isFetching || source.refreshing;
  const update = (patch: Partial<Parcel>, amountMode = edits?.amountMode, target = patch.items ? undefined : edits?.target) => {
    if (!o || !p) return;
    action.reset();
    setRevision(o.revision);
    setChanges({ parcel: { ...p, ...patch }, amountMode, target });
  };
  return <section className="ems-panel shipment-panel">
    <ShipmentBar service={serviceName || (service ? "FedEx" : "Документы FedEx")} back={back}
      busy={busy} history={view} count={service ? docs.length : 0} order={source}
      refresh={() => {
        action.reset();
        void history.refetch();
        if (service) void order.refetch().then(result => {
          if (result.isSuccess) setChanges(undefined);
        });
      }} />
    {busy && <Group my="sm" role="status"><Loader size="xs" />
      {action.isPending ? "Проверяем результат операции…" : "Загружаем данные…"}</Group>}
    {[order.error, history.error, action.error].map((e, i) => e &&
      <Alert role="alert" key={i} mt="sm" color="orange">{e.message}</Alert>)}
    {!service && history.isSuccess && !docs.length && <p>Документов пока нет.</p>}
    {docs.length > 0 && <div className="ems-section shipment-documents" id={view.id}
      hidden={!!service && !view.expanded}>
      <h3>Квитанции FedEx</h3>
      {docs.map(d => {
        const archived = d.state === "cancelled";
        const printable = ["ready", "saving", "cancelled"].includes(d.state);
        const base = path + d.id;
        return <div key={d.id} className="ems-doc">
          <Group gap="xs">
            <Badge color={archived ? "gray" : d.state === "ready" ? "teal" : "orange"}>{state[d.state]}</Badge>
            <b>{d.tracking ? <TrackingNumber value={d.tracking} delivery={d.delivery} /> : d.reference}</b>
            <span>{new Date(d.created).toLocaleString("ru-RU")}</span>
            <span>{d.service} · {d.duties} · {d.invoice === "ETD" ? "ETD" : "Manual Invoice"}</span>
          </Group>
          {printable && <Group gap="xs" mt="xs">
            <Button component="a" size="xs" color={archived ? "gray" : "teal.9"} variant="light"
              target="_blank" rel="noopener" href={base + "/label.pdf"} leftSection={<FileText size={14} />}>
              {archived ? "Отменённая квитанция PDF" : "Квитанция PDF"}</Button>
            {d.has_invoice && <Button component="a" variant="default" size="xs" target="_blank"
              rel="noopener" href={base + "/invoice.pdf"}>{d.invoice === "ETD" ? "Инвойс ETD" : "Инвойс ERP"} PDF</Button>}
            {d.state === "saving" && <Button size="xs" variant="subtle" disabled={busy}
              onClick={() => action.mutate({route: base + "/save"})}>Повторить сохранение в S3</Button>}
            {!archived && d.onec_sync === "pending" && <Button size="xs" variant="subtle" disabled={busy}
              onClick={() => action.mutate({route: base + "/sync-tracking"})}>Повторить запись в 1С</Button>}
          </Group>}
          {archived && <small>Отменено только в ERP. Заявка в FedEx не отменялась.</small>}
          {!archived && printable && <small>
            {d.invoice === "MANUAL" ? "Приложите бумажный инвойс к посылке. " :
              "Проверьте отметку ETD на этикетке. При EWO приложите также бумажные документы. "}
            {d.onec_sync === "synced" ? "Трек записан в 1С." : d.onec_sync === "pending"
              ? "Запись в 1С ожидает подтверждения. ERP повторит её автоматически." : "Сверьте трек с 1С."}
          </small>}
          {d.warning && <Alert color="orange" mt="xs">{d.warning} · {d.reference}</Alert>}
        </div>;
      })}
    </div>}
    {waiting && <Alert color="orange" mt="sm">До сверки с FedEx новый выпуск заблокирован.</Alert>}
    {o && !serviceName && <Alert color="orange" mt="sm">Выбранный тариф FedEx недоступен. Вернитесь к заказу и повторите расчёт.</Alert>}
    {o && p && service && serviceName && <fieldset disabled={busy}>
      <ShipmentForm invoice={o} parcel={p} pendingCurrency={!!o.valuation && !edits?.amountMode}
        tracking={previous?.tracking && <TrackingNumber value={previous.tracking} delivery={previous.delivery} />}
        sync={previous?.onec_sync}
        update={patch => {
          const recipient = patch.recipient;
          if (recipient && o.suggested && recipient.postal !== p.recipient.postal
            && recipient.region === o.parcel.recipient.region) {
            update({ ...patch, recipient: { ...recipient, region: "" } });
          } else update(patch);
        }}
        addressNote={o.suggested && p.recipient.region === o.parcel.recipient.region && <small>
          Регион подобран по индексу. Проверьте его перед отправкой.{" "}
          <a href="https://www.geonames.org/" target="_blank" rel="noreferrer">GeoNames</a> ·{" "}
          <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a>
          {p.country === "GB" && " · Contains Royal Mail data © Royal Mail copyright and database right 2022."}
        </small>}
        packaging={o.packaging && <div className="shipment-packaging" role={partial ? "alert" : "note"}>
          <b>{o.packaging.name} · из 1С</b>
          <span>Внутренние размеры по справочнику FedEx · {o.packaging.sizes}</span>
          <span>{partial ? "Заполните все три размера своей упаковки или очистите поля для " + o.packaging.name + "."
            : hasMeasurements(p) ? "В FedEx передадим вашу упаковку с указанными размерами."
              : "Размеры нужны только для своей упаковки."}</span>
        </div>}
        actions={
          <Button color="teal.8" leftSection={<PackageCheck size={16} />}
            disabled={busy || !!source.error || partial || !history.isSuccess || !order.isSuccess || waiting || !!o.blocked.length ||
              (!!o.valuation && !edits?.amountMode) || customsPending(p.items, edits?.target) ||
              previous?.state === "saving" || previous?.onec_sync === "pending" || checkGoods(p.items, p.gross).itemsBlocked}
            onClick={() => setConfirm(true)}>
            {previous ? "Перевыпустить квитанцию FedEx" : "Оформить FedEx с трек-номером"}
          </Button>
        }>
        <InvoiceHint order={o} />
        <InvoiceLines items={p.items} original={o.parcel.items} gross={p.gross} carrier="FedEx"
          productIds={o.product_ids}
          valuation={o.valuation} mode={edits?.amountMode} target={edits?.target}
          changeItems={(items, mode, target) => update({ items }, mode, target)} />
        <CarrierWarning invoice={o} service="FedEx" />
        {o.blocked.length > 0 && <Alert color="orange" mb="sm">{o.blocked.join(" ")}</Alert>}
        {previous && (previous.state === "saving" || previous.onec_sync === "pending") &&
          <p>Перевыпуск будет доступен после сохранения PDF в S3 и завершения записи трека в 1С.</p>}
      </ShipmentForm>
      {confirm && <Confirm order={o} parcel={p} service={service} previous={previous} close={() => setConfirm(false)}
        amountMode={edits?.amountMode}
        issue={body => { setConfirm(false); action.mutate({route: url + "/documents", body}); }} />}
    </fieldset>}
  </section>;
}
