import { ExternalLink, TriangleAlert } from "lucide-react";
import { useDelivery } from "./useDelivery";
import "./tracking-number.css";

export type Delivery = {
  document_id?: string | null;
  status: string;
  label: string;
  event_at: string | null;
  checked_at: string | null;
  unavailable: boolean;
};

const dateTime = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short" });

function timestamp(title: string, value: string | null) {
  const time = value ? Date.parse(value) : NaN;
  return Number.isFinite(time) ? title + " · " + dateTime.format(time) : "";
}

function DeliveryBadge({ data, tracking, statusOnly, showUnavailable }: {
  data: Delivery; tracking: string; statusOnly: boolean; showUnavailable: boolean;
}) {
  const { status, label, event_at, checked_at, unavailable } = useDelivery(data);
  const text = unavailable && !checked_at ? "Статус недоступен" : label;
  const details = [
    "Доставка · " + text,
    timestamp("Событие", event_at),
    timestamp("Проверено", checked_at),
    unavailable && (checked_at
      ? "Не удалось обновить статус. Показаны последние полученные данные."
      : "Не удалось получить статус у перевозчика."),
  ].filter(Boolean).join("\n");
  // Only ERP-issued FedEx labels use 12 digits. Manual numbers have no delivery object.
  if (!statusOnly && unavailable && /^\d{12}$/.test(tracking)) {
    return (
      <a className="delivery-badge" data-status={status} data-unavailable
        href={"https://www.fedex.com/fedextrack/?trknbr=" + encodeURIComponent(tracking)}
        target="_blank" rel="noopener noreferrer" onClick={event => event.stopPropagation()}
        title={details} aria-label={`Проверить в FedEx · ${tracking} (в новой вкладке). ${details}`}>
        {(checked_at || showUnavailable) && <><TriangleAlert size={12} aria-hidden="true" />{text} · </>}
        Проверить в FedEx <ExternalLink size={11} aria-hidden="true" />
      </a>
    );
  }
  return (
    <span className="delivery-badge" data-status={status} data-unavailable={unavailable || undefined}
      title={details} aria-label={details}>
      {unavailable && <TriangleAlert size={12} aria-hidden="true" />}
      {text}
    </span>
  );
}

export function TrackingNumber({ value, delivery, statusOnly = false, showUnavailable = false }: {
  value: string; delivery?: Delivery | null; statusOnly?: boolean; showUnavailable?: boolean;
}) {
  if (!value) return <>—</>;
  return <>
    <span className="tracking-value">{value}</span>
    {delivery && <> <DeliveryBadge data={delivery} tracking={value} statusOnly={statusOnly}
      showUnavailable={showUnavailable} /></>}
  </>;
}
