export type PostalFee = { fee_usd?: string; fee_krw?: string };

export function EmsFee({ fee }: { fee: PostalFee }) {
  if (!fee.fee_krw) return null;
  const won = Number(fee.fee_krw).toLocaleString("ru-RU") + " ₩";
  return (
    <span title="Стоимость отправки Korea Post. USD по курсу расчёта доставки ERP.">
      {" · "}<span style={{ whiteSpace: "nowrap" }}>{fee.fee_usd ? "$" + fee.fee_usd : "Курс USD недоступен"}</span>
      {" · "}<span style={{ whiteSpace: "nowrap" }}>{won}</span>
    </span>
  );
}
