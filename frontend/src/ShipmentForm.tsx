import { useId, useRef, useState, type ReactNode } from "react";
import { Alert, Badge, Button, Group, Modal, Stack, TextInput } from "@mantine/core";
import { ArrowLeft, ChevronDown, Files, MapPin, Package, RefreshCw } from "lucide-react";
import {
  AddressFields, checkGoods, countryName, usd, type Address, type Line, type Sender,
} from "./ShippingFields";
import { FedexFields, type FedexCheck } from "./FedexAddress";
import "./shipment.css";

export function useShipmentHistory(needsAttention: boolean) {
  const [choice, setExpanded] = useState<boolean>();
  const expanded = choice ?? needsAttention;
  const bar = useRef<HTMLDivElement>(null);
  const id = useId();
  const reveal = () => {
    setExpanded(true);
    bar.current?.scrollIntoView({ block: "start" });
  };
  return { expanded, setExpanded, bar, id, reveal };
}

export type ShipmentOrder = {
  status: string;
  refreshing: boolean;
  error: Error | null;
  refresh: () => void;
};

export function ShipmentBar({ back, service, test, busy, refresh, history, count, children, order }: {
  back?: () => void; service: string; test?: boolean; busy: boolean; refresh: () => void;
  history: ReturnType<typeof useShipmentHistory>; count: number; children?: ReactNode;
  order?: ShipmentOrder;
}) {
  return <div ref={history.bar} className="shipment-bar">
    {back && <Button variant="default" size="xs" leftSection={<ArrowLeft size={15} />} onClick={back}>
      К заказу
    </Button>}
    <strong>{service}</strong>
    {test !== undefined && <Badge variant="light" className={test ? "shipment-test" : "shipment-live"}>
      {test ? "Тестовый режим" : "Рабочий режим"}
    </Badge>}
    {order && !order.error && <span role="status">
      {order.refreshing ? "Обновляем заказ из 1С…" : "Статус в 1С · " + (order.status || "не указан")}
    </span>}
    <Group gap={6} className="shipment-tools">
      {count > 0 && <Button variant={history.expanded ? "light" : "default"} size="xs"
        leftSection={<Files size={15} />} aria-expanded={history.expanded} aria-controls={history.id}
        onClick={() => history.setExpanded(!history.expanded)}>
        Документы · {count}
      </Button>}
      <Button variant="subtle" size="xs" color="gray.8" className="shipment-refresh" aria-label="Обновить"
        title="Обновить данные из 1С и историю квитанций. Ручные правки в форме будут сброшены."
        disabled={busy} onClick={() => { order?.refresh(); refresh(); }}
        leftSection={<RefreshCw size={14} />}>Обновить</Button>
      {children}
    </Group>
    {order?.error && <Alert role="alert" color="orange">
      Не удалось обновить заказ. {order.error.message} Нажмите «Обновить» ещё раз.
    </Alert>}
  </div>;
}

export function ExporterDetails({ sender, lines }: { sender: Sender & { registration: string }; lines?: string[] }) {
  const { name, registration, street, city, region, postal, phone, mobile, email } = sender;
  const place = [postal, city, region?.toLowerCase() !== city?.toLowerCase() && region, !lines && street, "KR"];
  return <p>
    Отправитель · <b>{name}</b>{registration && <> · REG NO {registration}</>}<br />
    {place.filter(Boolean).join(", ")}<br />
    {lines?.map((line, i) => <span key={i}>Адрес {i + 1} · {line} · {Array.from(line).length} / 35<br /></span>)}
    {[phone, mobile !== phone && mobile, email].filter(Boolean).join(" · ")}
  </p>;
}

const displayDate = (date: string) => date.replace(/^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$/, "$3.$2.$1");

type ShipmentParcel = {
  country: string; recipient: Address; tax_id: string; items: Line[];
  length: number; width: number; height: number; gross: number;
};
type ShipmentInvoice = {
  number: string; channel: string; carrier: string; invoice_number: string; date?: string;
  sender: Sender & { registration: string }; demo?: boolean; invoice_date?: string;
};

export function ShipmentForm({ invoice, parcel, update, countryEditable, addressNote, packaging, fedex,
  children, actions, pendingCurrency, tracking, sync }: {
  invoice: ShipmentInvoice; parcel: ShipmentParcel; update: (patch: Partial<ShipmentParcel>) => void;
  countryEditable?: boolean; addressNote?: ReactNode; packaging?: ReactNode; fedex?: FedexCheck;
  children: ReactNode; actions: ReactNode; pendingCurrency: boolean; tracking?: ReactNode; sync?: string;
}) {
  const form = useRef<HTMLDivElement>(null);
  const { invalidRows, weightMismatch } = checkGoods(parcel.items, parcel.gross);
  const firstError = invalidRows[0];
  const jump = () => {
    const section = form.current?.querySelector(pendingCurrency
      ? ".shipment-valuation" : ".ems-lines tbody tr:nth-child(" + firstError + ")");
    const target = section?.querySelector<HTMLInputElement>(pendingCurrency
      ? 'input[type="radio"]' : 'input[data-error], input[aria-invalid="true"]');
    (target ?? section)?.scrollIntoView({ block: "center" });
    target?.focus({ preventScroll: true });
  };
  return <div className="shipment-form" ref={form}>
    <div className="shipment-meta">
      <b>{invoice.demo ? "Учебная накладная" : "Накладная"} № {invoice.number}</b>
      {invoice.channel && <span>{invoice.channel}</span>}
      {invoice.date && <span>{displayDate(invoice.date)}</span>}
      <span>Перевозчик в 1С · {invoice.carrier || "не указан"}</span>
      <details>
        <summary>Отправитель <ChevronDown size={14} /></summary>
        <ExporterDetails sender={invoice.sender} lines={fedex?.senderLines} />
      </details>
    </div>

    <div className="shipment-fields">
      <section>
        <h3><MapPin size={16} />Получатель</h3>
        <div className="shipment-address">
          {fedex ? <FedexFields parcel={parcel} update={update} check={fedex} /> : <>
            <AddressFields value={parcel.recipient} regionLabel="Регион (Province code)"
              change={recipient => update({ recipient })} />
            <TextInput label="Налоговый номер" size="xs" value={parcel.tax_id}
              onChange={e => update({ tax_id: e.currentTarget.value })} />
          </>}
        </div>
        {addressNote}
      </section>
      <section>
        <h3><Package size={16} />Посылка</h3>
        <div className="shipment-parcel">
          <TextInput label="Страна получателя" size="xs" readOnly value={countryName(parcel.country)}
            placeholder="Укажите код страны" />
          <TextInput label="Код страны" size="xs" error={fedex?.errors.country} readOnly={!countryEditable} maxLength={2}
            value={parcel.country} onChange={e => update({ country: e.currentTarget.value.toUpperCase() })} />
          <TextInput label={invoice.demo ? "Общий вес, г" : "Общий вес из 1С, г"} size="xs"
            value={parcel.gross || ""} readOnly />
          {!packaging && ([["length", "Длина"], ["width", "Ширина"], ["height", "Высота"]] as const).map(([key, title]) =>
            <TextInput key={key} type="number" min={1} size="xs" label={title + ", см"} value={parcel[key] || ""}
              onChange={e => update({ [key]: Number(e.currentTarget.value) })} />)}
        </div>
      </section>
    </div>
    {fedex?.warning}
    {packaging}
    <div className="shipment-goods">
      <h3>Товары и инвойс <span>· {parcel.items.length}</span></h3>
      {invoice.invoice_number && <span>Инвойс <b>{invoice.invoice_number}</b>
        {invoice.invoice_date && " · " + displayDate(invoice.invoice_date) + " (Корея)"}</span>}
    </div>
    {children}
    <div className="shipment-actions">
      <div className="shipment-summary" aria-live="polite">
        {fedex?.reason && <button type="button" className="fedex-reason" onClick={() => {
          const field = form.current?.querySelector<HTMLInputElement>('.shipment-fields input[aria-invalid="true"], .shipment-fields input[data-error]');
          (field ?? form.current?.querySelector(".fedex-warning"))?.scrollIntoView({ block: "center" });
          field?.focus({ preventScroll: true });
        }}>{fedex.reason}</button>}
        {pendingCurrency || firstError
          ? <button type="button" onClick={jump}>{pendingCurrency
            ? "Выберите способ расчёта в USD" : "Заполните строку " + firstError}</button>
          : <b>{parcel.gross} г · {usd(parcel.items.reduce((v, i) => v + i.cents, 0))}</b>}
        {weightMismatch && !pendingCurrency && !firstError && <button type="button" onClick={() =>
          form.current?.querySelector(".shipment-weights")?.scrollIntoView({ block: "center" })}>
          Сверить вес
        </button>}
        {tracking && <span>Трек · {tracking}</span>}
        {sync === "conflict" && <strong role="alert">Сверьте трек с 1С</strong>}
      </div>
      {actions}
    </div>
  </div>;
}

export function ShipmentDialog({ title, close, children, submit }: {
  title: string; close: () => void; children: ReactNode; submit: ReactNode;
}) {
  return <Modal opened onClose={close} centered size="lg" zIndex={1200}
    title={<b>{title}</b>} classNames={{ content: "shipment-dialog" }}
    closeButtonProps={{ "aria-label": "Закрыть параметры" }}>
    <Stack gap="xs">
      {children}
      <Group className="shipment-confirm" justify="flex-end" gap="xs">
        <Button size="sm" variant="default" onClick={close}>Отмена</Button>
        {submit}
      </Group>
    </Stack>
  </Modal>;
}
