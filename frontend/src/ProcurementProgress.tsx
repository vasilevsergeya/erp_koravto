export type PurchaseProgress = {
  status: string;
  total: number;
  sent: number;
  reserved: number;
  received: number;
  free: number;
};

export function PurchaseStatus({ data, compact = false }: {
  data?: PurchaseProgress | null;
  compact?: boolean;
}) {
  if (!data) return null;
  const details = [
    "Всего " + data.total,
    data.received && "получено " + data.received,
    data.sent && "ожидается " + data.sent,
    data.reserved && "в черновиках " + data.reserved,
    data.free && "к закупке " + data.free,
  ].filter(Boolean).join(" · ");
  return (
    <small className="purchase-progress" title={details}>
      <strong>Закупка · {data.status}</strong>
      {compact
        ? data.free > 0 && <span> · осталось {data.free} из {data.total} шт.</span>
        : <span style={{ display: "block" }}>{details} шт.</span>}
    </small>
  );
}
