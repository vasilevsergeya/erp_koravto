import { Alert, TextInput } from "@mantine/core";
import type { Address, Sender } from "./ShippingFields";

export type FedexRules = {
  address_chars: Record<string, string>;
  sender_street_lines: string[];
};
type Recipient = { recipient: Address; tax_id: string; country: string };
const labels = {
  name: "Имя или компания", street: "Адрес", city: "Город", region: "Регион (Province code)",
  postal: "Индекс", phone: "Телефон", mobile: "Мобильный", email: "Email",
  registration: "Регистрационный номер", tax_id: "Налоговый номер", country: "Код страны",
};

function showChar(char: string) {
  return /[\p{C}\p{Z}\p{M}]/u.test(char)
    ? "U+" + char.codePointAt(0)!.toString(16).toUpperCase().padStart(4, "0") : char;
}

function highlight(value: string, allowed: string) {
  const chars = Array.from(value);
  if (chars.every(c => allowed.includes(c))) return;
  return <span className="fedex-highlight" dir="ltr">
    {chars.map((c, i) => allowed.includes(c) ? c : <mark key={i}>{showChar(c)}</mark>)}
  </span>;
}

export function checkFedexAddress(order: FedexRules & {sender: Sender & {registration: string}}, parcel: Recipient) {
  const { address_chars: rules, sender, sender_street_lines: senderLines } = order;
  const { recipient, tax_id, country } = parcel;
  const [first = "", second = "", ...rest] = recipient.street.replaceAll("\r\n", "\n").split("\n");
  const lines = [first, second, rest.join(" ")];
  const regionCode = country === "US" || country === "CA";
  const values = { ...recipient, country, tax_id };
  const errors: Partial<Record<keyof typeof values, ReturnType<typeof highlight>>> = {};
  for (const key of Object.keys(values) as (keyof typeof values)[]) {
    if (key === "street") continue;
    const error = highlight(values[key], regionCode && key === "region" ? rules.region_code : rules[key]);
    if (error) errors[key] = error;
  }
  const rows = lines.map((value, i) => ({
    value, label: "Адрес " + (i + 1), count: Array.from(value).length, error: highlight(value, rules.street),
  }));
  const overflow = rows.filter(row => row.count > 35);
  const invalid = (Object.keys(errors) as (keyof typeof values)[]).map(key => labels[key]);
  for (const row of rows) if (row.error) invalid.push(row.label);
  const senderErrors = (Object.keys(sender) as (keyof typeof sender)[]).flatMap(key => {
    const value = key === "street" ? sender.street.replaceAll("\r\n", "\n").replaceAll("\n", " ") : sender[key];
    const error = highlight(value, key === "postal" ? rules.sender_postal : rules[key]);
    return error ? [<div key={key}>{labels[key]} · {error}</div>] : [];
  });
  if (senderLines.length > 3) senderErrors.push(<div key="length">Сократите адрес до трёх строк по 35 символов.</div>);
  if (!sender.registration || sender.registration.length > 25) {
    senderErrors.push(<div key="number">В регистрационном номере должно быть от 1 до 25 символов.</div>);
  }
  const reason = overflow.length ? "В строке адреса больше 35 символов"
    : invalid.length ? "Недопустимые символы у получателя"
    : senderErrors.length ? "Проверьте отправителя" : "";
  const warning = reason && <Alert color="red" className="fedex-warning" title="Выпуск и перевыпуск FedEx заблокированы">
    {overflow.map(row => <div key={row.label}>{row.label} · {row.count} из 35. Перенесите часть текста в другую строку или сократите адрес.</div>)}
    {!!invalid.length && <div>Получатель · {invalid.join(", ")}. Замените выделенные символы. Используйте буквы A–Z без диакритики.</div>}
    {!!senderErrors.length && <>Отправитель · попросите администратора исправить реквизиты в ERP, затем обновите форму.{senderErrors}</>}
  </Alert>;
  return { rows, reason, warning, errors, senderLines };
}

export type FedexCheck = ReturnType<typeof checkFedexAddress>;

export function FedexFields({ parcel, update, check }: {
  parcel: Recipient; update: (patch: Partial<Recipient>) => void; check: FedexCheck;
}) {
  const { recipient } = parcel;
  const edit = (key: keyof Address, value: string) => update({ recipient: { ...recipient, [key]: value } });
  const field = (key: keyof Address) => <TextInput label={labels[key]} size="xs" value={recipient[key]}
    error={check.errors[key]} onChange={e => edit(key, e.currentTarget.value)} />;
  return <>
    {field("name")}{field("phone")}{field("email")}
    <div className="fedex-street">
      {check.rows.map(({ label, value, count, error }, i) => <div className="fedex-row" key={label}>
        <TextInput label={label} size="xs" value={value} error={error || count > 35}
          onChange={e => edit("street", check.rows.map((row, j) => i === j ? e.currentTarget.value : row.value).join("\n"))} />
        <span className="fedex-count" data-overflow={count > 35} aria-live="polite">{count} / 35</span>
      </div>)}
    </div>
    {field("city")}{field("region")}{field("postal")}
    <TextInput label="Налоговый номер" size="xs" value={parcel.tax_id} error={check.errors.tax_id}
      onChange={e => update({ tax_id: e.currentTarget.value })} />
  </>;
}
