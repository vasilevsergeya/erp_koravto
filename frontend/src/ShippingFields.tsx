import { useState } from "react";
import { Alert, Button, Checkbox, Group, Radio, Stack, Text, TextInput } from "@mantine/core";
import { EmsHsField } from "./EmsHsField";
import { fitWeights } from "./shippingWeights";

export type Address = {
  name: string;
  phone: string;
  street: string;
  city: string;
  region: string;
  postal: string;
  email: string;
};
export type Sender = Address & { mobile: string };
export type Line = {
  part: string;
  qty: number;
  description: string;
  grams: number;
  hs: string;
  origin: string;
  cents: number;
};
const regionNames = new Intl.DisplayNames(["ru"], { type: "region", fallback: "none" });
export function countryName(code: string) {
  const iso = code.trim().toUpperCase();
  return /^[A-Z]{2}$/.test(iso) ? regionNames.of(iso) || "" : "";
}
export const countryText = (code: string) => [countryName(code), code].filter(Boolean).join(" · ");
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
export const usd = (cents: number) => (cents / 100).toFixed(2) + " USD";

export type AmountMode = "already_usd" | "convert";
export type Valuation = {
  currency: string; total: string; source: string[];
  as_of?: string; per_usd?: string; convert?: number[] | null; already_usd: number[] | null;
};

type InvoiceAmounts = { shipping: number; total: number; error?: string } | { error: string };
export type InvoiceTotals = {
  error?: string;
  already_usd?: InvoiceAmounts;
  convert?: InvoiceAmounts;
};

export function useInvoiceShipping(totals: InvoiceTotals | undefined, mode: AmountMode | undefined, items: Line[]) {
  const [included, setIncluded] = useState(false);
  const selected = totals?.[mode ?? "already_usd"];
  const values = selected && "shipping" in selected ? selected : undefined;
  const goods = items.reduce((sum, item) => sum + item.cents, 0);
  const total = values && goods + values.shipping;
  const error = totals?.error || selected?.error ||
    (!values ? "Не удалось получить суммы из 1С. Откройте накладную заново."
      : total !== values.total ? "Итог не совпадает с 1С. Проверьте накладную." : "");
  const control = <Stack gap={6}>
    <Checkbox label="Включать доставку в инвойс" checked={included}
      onChange={event => setIncluded(event.currentTarget.checked)} />
    {included && values && total !== undefined && <Stack gap={2} pl="xl" aria-live="polite">
      <Group justify="space-between"><Text size="sm">Товары</Text><Text size="sm">{usd(goods)}</Text></Group>
      <Group justify="space-between"><Text size="sm">Shipping</Text><Text size="sm">{usd(values.shipping)}</Text></Group>
      <Group justify="space-between" c={error ? "red" : "teal.9"}>
        <Text size="sm" fw={650}>Итого в инвойсе</Text><Text size="sm" fw={650}>{usd(total)}</Text>
      </Group>
      <Group justify="space-between">
        <Text size="sm">{mode === "convert" ? "Итого в 1С в пересчёте на USD" : "Итого в 1С"}</Text>
        <Text size="sm">{usd(values.total)}</Text>
      </Group>
    </Stack>}
    {included && error && <Alert color="red" title="Выпуск с доставкой недоступен">{error}</Alert>}
  </Stack>;
  return { included, blocked: included && !!error, control };
}

const sumUsd = (amounts: number[]) => usd(amounts.reduce((sum, value) => sum + value, 0));
const rateDate = (day?: string) => day?.split("-").reverse().join(".");

export function CarrierWarning({ invoice, service }: {
  invoice: { carrier: string; carrier_mismatch: boolean };
  service: "EMS" | "EMS Premium" | "FedEx";
}) {
  if (!invoice.carrier_mismatch) return null;
  return <Alert color="orange" my="xs">
    В 1С указан перевозчик «{invoice.carrier}». Вы оформляете {service}.
    {" "}Можно продолжить. Перевозчик в накладной не изменится.
  </Alert>;
}

export function AmountSummary({ info, mode }: { info?: Valuation; mode?: AmountMode }) {
  if (!info || !mode) return null;
  return <Alert color="blue">
    {mode === "convert"
      ? <>Товары в 1С на сумму {info.total} {info.currency}. Курс на {rateDate(info.as_of)} · 1 USD = {info.per_usd} {info.currency}.</>
      : <>Суммы строк уже в USD. Пересчёта по валюте 1С ({info.currency}) не будет.</>}
  </Alert>;
}

export function AddressFields<T extends Address>({
  value,
  change,
  regionLabel = labels.region,
}: {
  value: T;
  change: (v: T) => void;
  regionLabel?: string;
}) {
  return (
    <>
      {(Object.keys(labels) as (keyof Sender)[])
        .filter((k) => k in value)
        .map((k) => (
          <TextInput
            key={k}
            className={k === "street" ? "ems-street" : ""}
            label={k === "region" ? regionLabel : labels[k]}
            size="xs"
            value={String(value[k as keyof T] ?? "")}
            onChange={(e) => change({ ...value, [k]: e.currentTarget.value })}
          />
        ))}
    </>
  );
}

// Keep in sync with shipping_description in app/ems/parcel.py.
function shippingDescription(value: string) {
  const name = value.trim().replace(/&amp;/gi, "&");
  if (!/[a-z]/i.test(name) || /^[a-z0-9 .,/()-]+$/i.test(name)) return name;
  return name.replaceAll("&", " AND ")
    .replaceAll("+", " PLUS ").replaceAll("%", " PERCENT ").replaceAll("×", " X ")
    .replaceAll("\\", "/").replaceAll("[", "(").replaceAll("]", ")")
    .replaceAll(";", ",").replaceAll("=", " EQUALS ")
    .replace(/[‐‑‒–—−]/g, "-")
    .replace(/[!"#$'*:<>?@^_`{|}~«»‘’“”…•]|\p{Cc}/gu, " ")
    .replace(/\s+/g, " ").replace(/ +,/g, ",").trim();
}

export function shippingItems(items: Line[]) {
  return items.map(row => ({ ...row, description: shippingDescription(row.description) }));
}

function nameError(name: string) {
  if (name.length > 70) return `Сократите название до 70 знаков. Сейчас в нём ${name.length}.`;
  if (!/[a-z]/i.test(name) || !/^[a-z0-9 .,/()-]+$/i.test(name)) return "Укажите название на английском латиницей";
  return false;
}

function descriptionProps(value: string) {
  const name = shippingDescription(value);
  const error = nameError(name);
  const description = !error && name !== value.trim() ? `В документах будет «${name}»` : undefined;
  return { error, description };
}

const validHs = (hs: string) => /^[0-9]{6,10}$/.test(hs);

export function checkGoods(items: Line[], gross: number) {
  const net = items.reduce((v, r) => v + r.grams, 0);
  const invalidRows = items.map((row, i) => (
    nameError(shippingDescription(row.description)) || !validHs(row.hs) || !row.grams || !row.origin || !countryName(row.origin)
      ? i + 1 : 0
  )).filter(Boolean);
  const itemsBlocked = !items.length || items.length > 30 || !!invalidRows.length || !(gross > 0);
  const weightMismatch = gross > 0 && items.length > 0 && items.every(row => row.grams > 0) && net !== gross;
  return { net, invalidRows, itemsBlocked, weightMismatch };
}

export function InvoiceLines({ items, original, gross, carrier, changeItems, valuation, mode, productIds,
  rejectedHs, focusHs, onHsFocused }: {
  items: Line[];
  original: Line[];
  gross: number;
  carrier: "EMS" | "FedEx";
  productIds?: { mpid: string; nspid: string; spid: string }[];
  rejectedHs?: Map<number, Set<string>>;
  focusHs?: number;
  onHsFocused?: () => void;
  changeItems: (items: Line[], mode?: AmountMode) => void;
  valuation?: Valuation;
  mode?: AmountMode;
}) {
  const { net, invalidRows, itemsBlocked, weightMismatch } = checkGoods(items, gross);
  const pending = !!valuation && !mode;
  const editLine = (index: number, patch: Partial<Line>) =>
    changeItems(items.map((row, i) => i === index ? { ...row, ...patch } : row));
  const applyWeights = (weights: number[]) =>
    changeItems(items.map((row, i) => ({ ...row, grams: weights[i] })));
  const modified = items.some((row, i) => row.grams !== original[i].grams);
  const missing = items.some(row => !row.grams);
  const fitted = fitWeights(items, gross);
  return (
    <>
      {valuation && <Alert className="shipment-valuation" role="group" color="blue" mb={6}>
        <Radio.Group label={`Стоимость товаров в 1С · ${valuation.total} ${valuation.currency}`}
          value={mode ?? ""} onChange={(v) => {
            const selected = v as AmountMode;
            const cents = valuation[selected];
            if (cents) changeItems(items.map((item, i) => ({...item, cents: cents[i]})), selected);
          }}>
          <div className="shipment-choices">
            {valuation.convert ? <Radio value="convert"
              label={`Пересчитать из ${valuation.currency} в USD · ${sumUsd(valuation.convert)}`}
              description={`1 USD = ${valuation.per_usd} ${valuation.currency} · Frankfurter · ${rateDate(valuation.as_of)}`} />
              : <span>Пересчёт в USD недоступен. Проверьте валюту, курс и суммы строк.</span>}
            {valuation.already_usd && <Radio value="already_usd"
              label={`Суммы уже в USD · ${sumUsd(valuation.already_usd)}`}
              description="Выберите, только если цены в накладной фактически указаны в долларах." />}
          </div>
        </Radio.Group>
      </Alert>}
      {!!items.length && <Stack className="shipment-weights" gap={3} my={6}>
        <Group gap="xs">
          <Text size="sm" fw={600} aria-live="polite">
            Товары · {net} г · Посылка · {gross} г
          </Text>
          <Button size="xs" variant="light" color="teal.9" type="button" disabled={!fitted || (!missing && net === gross)}
            onClick={() => fitted && applyWeights(fitted)}>Подогнать под общий вес</Button>
          {modified && <Button size="xs" variant="subtle" color="gray" type="button"
            onClick={() => applyWeights(original.map(row => row.grams))}>Вернуть исходные веса</Button>}
        </Group>
        <Text size="xs" c="dimmed">
          Вес в граммах указан за всю строку с учётом количества.{" "}
          {!gross ? "Укажите общий вес в 1С." :
            gross < items.length ? "На каждую строку нужен хотя бы 1 г. Проверьте общий вес." :
            !fitted ? "На пустые строки не хватает веса. Уточните вес каждой позиции вручную." :
            missing ? "Остаток распределится только между пустыми строками по количеству штук." :
            "Подгонка распределит общий вес пропорционально текущим весам строк."}
        </Text>
        {modified && <Text size="xs" c="blue.9">
          Проверьте вес товаров без упаковки. Правки действуют только для этих документов. Вес в 1С не изменится.
        </Text>}
      </Stack>}
      <div className="ems-scroll">
        <table className="ems-lines">
          <thead>
            <tr>
              {["№ · Артикул", "Название на английском", "Шт.", "Нетто, г", "HS-код", "Страна", "Сумма"].map((t) => (
                <th key={t}>{t}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {items.map((row, i) => (
              <tr key={i} className={rejectedHs?.get(i)?.has(row.hs) ? "ems-hs-rejected" : undefined}>
                <td>{i + 1} · {row.part}
                  {productIds?.[i] && <Text component="div" size="xs" c="dimmed">
                    M-PID {productIds[i].mpid}<br />
                    NS-PID {productIds[i].nspid} · S-PID {productIds[i].spid}
                  </Text>}
                </td>
                <td data-label="Название на английском">
                  <TextInput size="xs" aria-label={`Название позиции ${i+1}`}
                    value={row.description} maxLength={250} title={row.description}
                    {...descriptionProps(row.description)}
                    onChange={e => editLine(i, { description: e.currentTarget.value })} />
                </td>
                <td>{row.qty}</td>
                <td data-label="Нетто, г">
                  <TextInput size="xs" aria-label={`Нетто строки ${i+1}, г`} inputMode="numeric"
                    description={original[i].grams !== row.grams && original[i].grams
                      ? `Было ${original[i].grams} г` : undefined}
                    maxLength={7} placeholder="Граммы" value={row.grams || ""} error={!row.grams}
                    onChange={e => {
                      const v = e.currentTarget.value.trim();
                      if (/^[0-9]{0,7}$/.test(v)) editLine(i, { grams: Number(v) });
                    }} />
                </td>
                <td data-label="HS-код">
                  {carrier === "EMS" ? <EmsHsField index={i} hs={row.hs} rejected={rejectedHs?.get(i)}
                    focus={focusHs === i} onFocused={onHsFocused}
                    error={!validHs(row.hs) && (row.hs ? "6–10 цифр" : "Укажите код")}
                    onChange={hs => editLine(i, { hs })} /> :
                  <TextInput size="xs" aria-label={`HS-код позиции ${i+1}`} inputMode="numeric"
                    autoComplete="off" placeholder="6–10 цифр" value={row.hs}
                    error={!validHs(row.hs) && (row.hs ? "6–10 цифр" : "Укажите код")}
                    onChange={e => editLine(i, { hs: e.currentTarget.value.trim() })} />}
                </td>
                <td data-label="Страна">{original[i].origin ? countryText(row.origin) : (
                  <TextInput size="xs" aria-label={`Страна производства позиции ${i+1}`}
                    maxLength={2} placeholder="Код" value={row.origin}
                    description={countryName(row.origin)} error={!countryName(row.origin)}
                    onChange={e => editLine(i, { origin: e.currentTarget.value.toUpperCase() })} />
                )}</td>
                <td>{!pending && usd(row.cents)}
                  {valuation && <div><small>1С · {valuation.source[i]}</small></div>}
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <td colSpan={2}>Всего позиций · {items.length}</td>
              <td>{items.reduce((v, r) => v + r.qty, 0)}</td>
              <td>{net}</td>
              <td colSpan={2}>Брутто · {gross} г</td>
              <td>{pending ? "—" : usd(items.reduce((v, r) => v + r.cents, 0))}</td>
            </tr>
          </tfoot>
        </table>
      </div>
      {weightMismatch && <Alert color="orange" mt="xs" title="Вес посылки отличается от веса товаров">
        Посылка весит {gross} г, товары — {net} г. Посылка {gross > net ? "тяжелее" : "легче"} на {Math.abs(gross - net)} г.
        {" "}Оформление доступно без изменения веса.
      </Alert>}
      {itemsBlocked && <Alert color="orange" title="Проверьте товары перед оформлением">
        {(!items.length || items.length > 30) && <div>Для {carrier} нужно от 1 до 30 позиций. Заявка не отправлена.</div>}
        {!(gross > 0) && <div>Укажите полный вес посылки в 1С.</div>}
        {!!invalidRows.length && <div>Заполните выделенные поля в строках {invalidRows.join(", ")}.</div>}
      </Alert>}
    </>
  );
}
