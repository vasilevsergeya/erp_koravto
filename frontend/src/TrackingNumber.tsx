import { useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { ExternalLink, History, TriangleAlert, X } from "lucide-react";
import { api } from "./api";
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

type HistoryData = {
  document_id: string;
  tracking: string | null;
  events: {
    status: string;
    label: string;
    event_at: string | null;
    checked_at: string;
    source: "snapshot" | "poll" | "carrier";
  }[];
};

function DeliveryHistory({ id, tracking, close }: {
  id: string; tracking: string; close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useId();
  const carrier = tracking.startsWith("UP") ? "EMS Premium" : tracking.startsWith("EG") ? "EMS" : "FedEx";
  const history = useQuery({
    queryKey: ["shipment-history", id, tracking],
    queryFn: async () => {
      const data = await api<HistoryData>("/api/shipment-statuses/" + encodeURIComponent(id) + "/history");
      if (data.document_id !== id || !Array.isArray(data.events) ||
        (data.tracking !== tracking && !(data.tracking === null && !data.events.length))) {
        throw new Error("История не соответствует квитанции");
      }
      return data.events;
    },
    retry: false, gcTime: 0,
  });
  useLayoutEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => el.close();
  }, []);

  // Keep Escape inside the top dialog when opened from a Mantine drawer.
  return createPortal(
    <dialog ref={dialog} className="delivery-history" aria-labelledby={title}
      data-mantine-stop-propagation="true"
      onCancel={event => { event.preventDefault(); close(); }}
      onClick={event => {
        event.stopPropagation();
        if (event.target === event.currentTarget) close();
      }}>
      <div>
        <header>
          <div>
            <h2 id={title}>История статусов</h2>
            {carrier} · <span className="tracking-value">{tracking}</span>
          </div>
          <button type="button" aria-label="Закрыть историю статусов" data-mantine-stop-propagation="true"
            onClick={close}><X size={19} aria-hidden /></button>
        </header>
        {history.isPending && <p role="status">Загружаем историю…</p>}
        {history.isError && <p role="alert">
          Не удалось загрузить историю.{" "}
          <button type="button" data-mantine-stop-propagation="true"
            onClick={() => {
              dialog.current?.focus();
              void history.refetch();
            }}>Повторить</button>
        </p>}
        {history.data?.length === 0 && <p role="status">Сохранённых статусов пока нет.</p>}
        {!!history.data?.length && <>
          <ol aria-label="Сначала новые статусы" tabIndex={0} data-mantine-stop-propagation="true">
            {history.data.map((event, index) => (
              <li key={index} data-status={event.status}>
                <strong>{event.label}</strong>
                {event.event_at && <time dateTime={event.event_at}>{timestamp("Событие", event.event_at)}</time>}
                <time dateTime={event.checked_at}>
                  {timestamp(event.source === "snapshot" ? "Проверка ERP" : "Получено в ERP", event.checked_at)}
                </time>
                {event.source === "snapshot" && <small>Последний известный статус на момент запуска истории</small>}
              </li>
            ))}
          </ol>
          <footer>Время устройства · {dateTime.resolvedOptions().timeZone}</footer>
        </>}
      </div>
    </dialog>,
    document.body,
  );
}

function DeliveryBadge({ data, tracking, statusOnly, showUnavailable }: {
  data: Delivery; tracking: string; statusOnly: boolean; showUnavailable: boolean;
}) {
  const { status, label, event_at, checked_at, unavailable } = useDelivery(data);
  const [opened, setOpened] = useState(false);
  const id = data.document_id;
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
  const fedex = !statusOnly && unavailable && /^\d{12}$/.test(tracking);
  const badge = <>{unavailable && <TriangleAlert size={12} aria-hidden />}{text}</>;
  return <>
    {fedex && <a className="delivery-badge" data-status={status} data-unavailable
        href={"https://www.fedex.com/fedextrack/?trknbr=" + encodeURIComponent(tracking)}
        target="_blank" rel="noopener noreferrer" onClick={event => event.stopPropagation()}
        title={details} aria-label={`Проверить в FedEx · ${tracking} (в новой вкладке). ${details}`}>
        {(checked_at || showUnavailable) && <>{badge} · </>}
        Проверить в FedEx <ExternalLink size={11} aria-hidden="true" />
    </a>}
    {id ? <>
      <button type="button" className={fedex ? "delivery-history-link" : "delivery-badge"}
        data-status={status} data-unavailable={unavailable || undefined} aria-haspopup="dialog"
        title={"История статусов\n" + details} aria-label={`История статусов · ${tracking} · ${text}`}
        onClick={event => { event.stopPropagation(); setOpened(true); }}>
        <History size={12} aria-hidden />{fedex ? "История" : badge}
      </button>
      {opened && <DeliveryHistory id={id} tracking={tracking.trim().toUpperCase()} close={() => setOpened(false)} />}
    </> : !fedex && <span className="delivery-badge" data-status={status}
      data-unavailable={unavailable || undefined} title={details} aria-label={details}>{badge}</span>}
  </>;
}

export function TrackingNumber({ value, delivery, statusOnly = false, showUnavailable = false }: {
  value: string; delivery?: Delivery | null; statusOnly?: boolean; showUnavailable?: boolean;
}) {
  if (!value) return <>—</>;
  return <>
    <span className="tracking-value">{value}</span>
    {delivery && <> <DeliveryBadge key={delivery.document_id + ":" + value}
      data={delivery} tracking={value} statusOnly={statusOnly}
      showUnavailable={showUnavailable} /></>}
  </>;
}
