import { useRef, useState } from "react";
import { ActionIcon, Alert, Button, Checkbox, Group, Radio, Stack, Text, Textarea, TextInput } from "@mantine/core";
import { Plus, Trash2 } from "lucide-react";
import { EmsHsField } from "./EmsHsField";
import { ShipmentArticleField, type ShipmentProduct } from "./ShipmentArticleField";
import {
  adjustmentText, fitCustoms, fittedUnit, formatUnit, lineCents, MAX_LINE_CENTS, MIN_UNIT_CENTS, parseCents, resizeLine, validUnit,
} from "./customs";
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
type Goods = {
  part: string;
  qty: number;
  description: string;
  grams: number;
  hs: string;
  origin: string;
  cents: number;
};
export type Line = Goods & {
  sourceIndex: number | null;
  invalidSku?: boolean;
  addedId?: number;
  kind?: string;
  sourceKind?: string;
  catalogProduct?: ShipmentProduct;
  autoWeight?: boolean;
  fittedPrice?: boolean;
  checkOrigin?: boolean;
  priceInput?: string;
  // Keep the exact ratio across intermediate edits, including clearing qty.
  basis?: { qty: number; cents: number };
};
export type ProductIds = ({ mpid: string; nspid: string; spid: string } | null)[];
export const sourceLines = (items: Goods[], ids?: ProductIds, kinds?: string[]): Line[] => items.map((row, sourceIndex) => ({
  ...row, sourceIndex, invalidSku: ids?.[sourceIndex] === null,
  sourceKind: kinds?.[sourceIndex] ?? ids?.[sourceIndex]?.mpid.slice(row.part.length + 1),
}));
const goodsTotal = (items: Line[]) => items.reduce((sum, item) => sum + item.cents, 0);
export const customsPending = (items: Line[], target?: string) =>
  target !== undefined && parseCents(target) !== goodsTotal(items);

export function customsDeclaration(items: Line[]) {
  return {
    total_cents: goodsTotal(items),
    rows: items.map(({ sourceIndex, kind, fittedPrice }) => ({
      source_index: sourceIndex, kind, ...(fittedPrice && { fitted: true }),
    })),
  };
}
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
  fedex = false,
}: {
  value: T;
  change: (v: T) => void;
  regionLabel?: string;
  fedex?: boolean;
}) {
  return (
    <>
      {(Object.keys(labels) as (keyof Sender)[])
        .filter((k) => k in value)
        .map((k) => fedex && k === "street" ? (
          <Textarea key={k} className="ems-street" label={labels.street} size="xs" autosize minRows={3}
            description="FedEx · до 3 строк по 35 знаков. Enter для переноса строки."
            value={value.street} onChange={e => change({ ...value, street: e.currentTarget.value })} />
        ) : (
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
  return items.map(({ part, qty, description, grams, hs, origin, cents }) => ({
    part: part.trim(), qty, description: shippingDescription(description), grams, hs, origin, cents,
  }));
}

function nameError(name: string) {
  if (!name) return "Укажите название";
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
const validPart = (part: string) => /^(?!.*[;=&])[ -~]{1,70}$/.test(part.trim());
const validKind = (kind?: string) => kind === undefined || /^[A-Z0-9][A-Z0-9_-]{0,29}$/.test(kind);

function skuKind(value = "") {
  const code = value.trim().toUpperCase();
  return ({ RENAULT: "RNKR", SSANGYONG: "SSYG", MOBIS: "MOBS" } as Record<string, string>)[code] ?? code;
}

function fromCatalog(product: ShipmentProduct, original: Line[], qty: number): Partial<Line> {
  const kind = skuKind(product.kind);
  // The catalog has no country of manufacture. Only reuse a country from
  // this invoice for the identical part and type, with no conflicting codes.
  const origins = new Set(original.filter(row =>
    row.part.toUpperCase() === product.part.toUpperCase() && skuKind(row.sourceKind) === kind
  ).map(row => row.origin).filter(Boolean));
  const origin = product.origin || (origins.size === 1 ? [...origins][0] : "");
  const priceInput = product.cents ? formatUnit(product.cents, 1) : "";
  return {
    part: product.part, kind, description: product.description, hs: product.hs,
    origin: origin || "KR", checkOrigin: !origin,
    catalogProduct: product, autoWeight: true, grams: qty * product.grams,
    priceInput, basis: undefined, fittedPrice: false, cents: lineCents(priceInput, qty) ?? 0,
  };
}

function priceError(row: Line) {
  if (!row.qty) return false;
  if (row.priceInput === "") return "Укажите цену";
  if (row.priceInput !== undefined && !validUnit(row.priceInput)) return "Цена от 0,10 USD, до 6 знаков после запятой";
  if (row.cents > MAX_LINE_CENTS || (row.priceInput !== undefined && !row.cents)) return "Сумма до 9 999 999,99 USD";
  if (row.cents < MIN_UNIT_CENTS * row.qty) return "От 0,10 USD за штуку";
  return false;
}

function changeQty(row: Line, qty: number): Partial<Line> {
  const weight = row.autoWeight && row.catalogProduct ? { grams: row.catalogProduct.grams * qty } : {};
  if (row.priceInput !== undefined) return { ...weight, qty, cents: lineCents(row.priceInput, qty) ?? 0 };
  // Editing the quantity reuses the visible price, not a fractional cent
  // hidden in a previous fitting adjustment.
  if (row.fittedPrice) {
    const unit = fittedUnit(row.cents, row.qty).unit;
    return { ...weight, qty, priceInput: formatUnit(unit, 1), cents: unit * qty,
      fittedPrice: false, basis: undefined };
  }
  const basis = row.basis ?? { qty: row.qty, cents: row.cents };
  return { ...weight, qty, basis, cents: resizeLine(basis.cents, basis.qty, qty) };
}

export function checkGoods(items: Line[], gross: number, pending = false) {
  const net = items.reduce((v, r) => v + r.grams, 0);
  const invalidRows = items.map((row, i) => (
    nameError(shippingDescription(row.description)) || !validHs(row.hs) || !row.grams || row.grams > 9_999_999 || !countryName(row.origin)
    || row.invalidSku || !validPart(row.part) || !validKind(row.kind) || !row.qty || (!pending && priceError(row))
      ? i + 1 : 0
  )).filter(Boolean);
  const itemsBlocked = !items.length || items.length > 30 || !!invalidRows.length || !(gross > 0);
  const weightMismatch = gross > 0 && items.length > 0 && items.every(row => row.grams > 0) && net !== gross;
  return { net, invalidRows, itemsBlocked, weightMismatch };
}

export function InvoiceLines({ items, original, gross, carrier, changeItems, valuation, mode, productIds, target, demo,
  rejectedHs, focusHs, onHsFocused }: {
  items: Line[];
  original: Line[];
  gross: number;
  carrier: "EMS" | "FedEx";
  productIds?: ProductIds;
  rejectedHs?: Map<number, Set<string>>;
  focusHs?: number;
  onHsFocused?: () => void;
  changeItems: (items: Line[], mode?: AmountMode, target?: string) => void;
  target?: string;
  demo?: boolean;
  valuation?: Valuation;
  mode?: AmountMode;
}) {
  const pending = !!valuation && !mode;
  const { net, invalidRows, itemsBlocked, weightMismatch } = checkGoods(items, gross, pending);
  const addedId = useRef(0);
  const emptyProduct = {
    kind: carrier === "FedEx" ? "" : undefined, catalogProduct: undefined, autoWeight: false, checkOrigin: true,
    description: "", cents: 0, basis: undefined, fittedPrice: false, priceInput: "", grams: 0, origin: "KR", hs: "",
  };
  const addLine = () => changeItems([...items, {
    sourceIndex: null, addedId: ++addedId.current, part: "", qty: 1, ...emptyProduct,
  }]);
  const editLine = (index: number, patch: Partial<Line>) =>
    changeItems(items.map((row, i) => i === index ? { ...row, ...patch } : row), mode,
      patch.cents === undefined ? target : undefined);
  const applyWeights = (weights: number[]) =>
    changeItems(items.map((row, i) => ({ ...row, grams: weights[i],
      autoWeight: row.autoWeight && weights[i] === row.grams })), mode, target);
  const originalWeights = items.map(row => row.sourceIndex === null ? row.grams : original[row.sourceIndex].grams);
  const modified = items.some((row, i) => row.grams !== originalWeights[i]);
  const missing = items.some(row => !row.grams);
  const fitted = items.every(row => row.qty > 0) ? fitWeights(items, gross) : undefined;
  const total = goodsTotal(items);
  const value = target ?? (total / 100).toFixed(2);
  const requested = parseCents(value);
  const adjustment = items.some(row => row.priceInput !== undefined && priceError(row))
    ? { error: "Укажите корректные цены для распределения." }
    : requested === undefined
    ? { error: "Введите сумму в USD с точностью до цента." }
    : fitCustoms(items, requested);
  const outstanding = customsPending(items, target);
  const fitPrices = () => {
    const amounts = adjustment.cents;
    if (amounts) changeItems(items.map((row, i) => ({
      ...row, cents: amounts[i], priceInput: undefined, basis: undefined, fittedPrice: true,
    })));
  };
  return (
    <>
      {valuation && <Alert className="shipment-valuation" role="group" color="blue" mb={6}>
        <Radio.Group label={`Стоимость товаров в 1С · ${valuation.total} ${valuation.currency}`}
          value={mode ?? ""} onChange={(v) => {
            const selected = v as AmountMode;
            const cents = valuation[selected];
            if (cents) changeItems(items.map(item => {
              const i = item.sourceIndex;
              if (i === null) return item;
              const basis = { qty: original[i].qty, cents: cents[i] };
              return { ...item, basis, fittedPrice: false, priceInput: undefined, cents: resizeLine(basis.cents, basis.qty, item.qty) };
            }), selected);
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
          <Button size="xs" variant="light" color="teal.9" type="button" disabled={demo || !fitted || (!missing && net === gross)}
            onClick={() => fitted && applyWeights(fitted)}>Подогнать под общий вес</Button>
          {modified && <Button size="xs" variant="subtle" color="gray" type="button"
            onClick={() => applyWeights(originalWeights)}>Вернуть исходные веса</Button>}
        </Group>
        <Text size="xs" c="dimmed">
          Вес в граммах указан за всю строку с учётом количества.{" "}
          {!gross ? "Укажите общий вес в 1С." :
            gross < items.length ? "На каждую строку нужен хотя бы 1 г. Проверьте общий вес." :
            items.some(row => !row.qty) ? "Для распределения укажите количество в каждой строке." :
            !fitted ? "На пустые строки не хватает веса. Уточните вес каждой позиции вручную." :
            missing ? "Остаток распределится только между пустыми строками по количеству штук." :
            "Подгонка распределит общий вес пропорционально текущим весам строк."}
        </Text>
        {modified && <Text size="xs" c="blue.9">
          Проверьте вес товаров без упаковки. Правки действуют только для этих документов. Вес в 1С не изменится.
        </Text>}
      </Stack>}
      {!demo && <div className="shipment-customs">
        <Group align="end" gap="xs">
          <TextInput label="Customs value" aria-label="Customs value" size="xs" inputMode="decimal"
            autoComplete="off" maxLength={14} rightSection="USD" rightSectionWidth={42}
            disabled={pending || !items.length} value={pending ? "" : value}
            onChange={event => changeItems(items, mode, event.currentTarget.value)}
            error={outstanding && !!adjustment.error}
            onKeyDown={event => {
              if (event.key === "Enter") { event.preventDefault(); fitPrices(); }
            }} />
          <Button size="xs" type="button" color="teal.9" variant="light" onClick={fitPrices}
            disabled={pending || !adjustment.cents}>Подогнать</Button>
          <Text size="sm" fw={600} aria-live="polite" mb={4}>Товары · {pending ? "—" : usd(total)}</Text>
          <Button size="xs" type="button" variant="default" ml="auto" leftSection={<Plus size={14} />}
            onClick={addLine} disabled={pending || items.length >= 30}>Добавить строку</Button>
        </Group>
        {outstanding && <Group gap={6} role="alert">
          <Text size="xs">{adjustment.error || "Нажмите «Подогнать», чтобы распределить сумму по товарам."}</Text>
          <Button size="compact-xs" variant="subtle" color="gray.8" type="button" onClick={() => changeItems(items)}>
            Вернуть сумму товаров
          </Button>
        </Group>}
        <Text size="xs" c="#486179" mt={4}>
          {pending ? "Сначала выберите способ расчёта в USD." :
            "От 0,10 USD за штуку. При подгонке цена округляется до цента. Поправка идёт на самый дорогой товар."}
          {" "}Правки не меняют 1С. «Обновить» вернёт исходные данные.
        </Text>
      </div>}
      <fieldset disabled={demo} className="ems-scroll">
        <table className="ems-lines">
          <thead>
            <tr>
              {["№ · Артикул", "Название на английском", "Шт.", "Нетто, г", "HS-код", "Страна", "Цена, USD", "Сумма, USD", ""].map((t) => (
                <th key={t}>{t}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {items.map((row, i) => {
              const idx = row.sourceIndex;
              const source = idx === null ? undefined : original[idx];
              const ids = idx !== null ? productIds?.[idx] :
                carrier === "FedEx" && row.kind && validKind(row.kind) && validPart(row.part)
                  ? { mpid: row.part.trim() + "_" + row.kind, nspid: row.part.trim(), spid: "NO" } : undefined;
              const price = (row.qty && row.cents <= MAX_LINE_CENTS ? row : row.basis) ?? row;
              const rounded = row.fittedPrice ? fittedUnit(price.cents, price.qty) : undefined;
              const priceText = rounded ? formatUnit(rounded.unit, 1) : formatUnit(price.cents, price.qty);
              return <tr key={idx ?? "new-" + row.addedId} className={rejectedHs?.get(i)?.has(row.hs) ? "ems-hs-rejected" : undefined}>
                <td>
                  <div className="shipment-part">
                    <span>{i + 1} ·</span>
                    {source ? <strong>{row.part}</strong> :
                      <ShipmentArticleField index={i} part={row.part}
                        error={!validPart(row.part) && (row.part.trim() ? "Проверьте артикул" : "Введите артикул")}
                        onChange={part => editLine(i, row.catalogProduct ? { ...emptyProduct, part } : { part })}
                        onSelect={product => editLine(i, fromCatalog(product, original, row.qty))} />}
                  </div>
                  <div className="shipment-row-extra">
                    {!source && carrier === "FedEx" &&
                      <TextInput aria-label={`Тип товара позиции ${i+1}`} size="xs" placeholder="Тип для SKU"
                        title="Тип товара для SKU" maxLength={30} value={row.kind}
                        error={!validKind(row.kind) && "Укажите тип"}
                        onChange={event => {
                          const kind = event.currentTarget.value.trim().toUpperCase();
                          editLine(i, row.catalogProduct && kind !== row.kind ? { ...emptyProduct, kind } : { kind });
                        }} />}
                    {!source && !row.catalogProduct && !row.part &&
                      <span>Поиск по артикулу от 6 символов</span>}
                    {!source && carrier === "EMS" && row.catalogProduct && <span>Тип · {row.catalogProduct.kind}</span>}
                    {source && (row.invalidSku || !validPart(row.part)) && <Text size="xs" c="red.8">
                      {row.invalidSku ? "Проверьте артикул и тип товара для SKU FedEx." : "Проверьте артикул."}
                      {" "}Исправьте данные в 1С или замените строку вручную.
                    </Text>}
                    {ids && <span>M-PID {ids.mpid} · NS-PID {ids.nspid} · S-PID {ids.spid}</span>}
                    {row.checkOrigin && <span className="shipment-check-origin">
                      Проверьте страну производства. По умолчанию — KR (Республика Корея).
                    </span>}
                    {rounded?.adjustment && row.qty && row.cents <= MAX_LINE_CENTS ?
                      <strong className="shipment-adjustment">
                        {adjustmentText(rounded.adjustment)} · {row.qty} × {priceText} {rounded.adjustment > 0 ? "+" : "−"}{" "}
                        {(Math.abs(rounded.adjustment) / 100).toFixed(2)} = {(row.cents / 100).toFixed(2)} USD
                      </strong> : null}
                  </div>
                </td>
                <td data-label="Название на английском">
                  <TextInput size="xs" aria-label={`Название позиции ${i+1}`}
                    value={row.description} maxLength={250} title={row.description}
                    {...descriptionProps(row.description)}
                    onChange={e => editLine(i, { description: e.currentTarget.value })} />
                </td>
                <td data-label="Шт.">
                  <TextInput size="xs" aria-label={`Количество позиции ${i+1}`} inputMode="numeric"
                    maxLength={7} disabled={pending} value={row.qty || ""} error={!row.qty && "От 1"}
                    onChange={event => {
                      const v = event.currentTarget.value.trim();
                      if (/^[0-9]{0,7}$/.test(v)) editLine(i, changeQty(row, Number(v)));
                    }} />
                </td>
                <td data-label="Нетто, г">
                  <TextInput size="xs" aria-label={`Нетто строки ${i+1}, г`} inputMode="numeric"
                    description={source?.grams && source.grams !== row.grams
                      ? `Было ${source.grams} г` : undefined}
                    maxLength={7} placeholder="Граммы" value={row.grams || ""} error={!row.grams || (row.grams > 9_999_999 && "До 9 999 999 г")}
                    onChange={e => {
                      const v = e.currentTarget.value.trim();
                      if (/^[0-9]{0,7}$/.test(v)) editLine(i, { grams: Number(v), autoWeight: false });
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
                <td data-label="Страна">{source?.origin ? (
                  <span className="shipment-origin" title={countryText(row.origin)}>{row.origin}<small>{countryName(row.origin)}</small></span>
                ) : (
                  <TextInput size="xs" aria-label={`Страна производства позиции ${i+1}`}
                    maxLength={2} placeholder="Код" value={row.origin}
                    description={countryName(row.origin)} error={!countryName(row.origin) && "Укажите код"}
                    onChange={e => editLine(i, { origin: e.currentTarget.value.toUpperCase(), checkOrigin: false })} />
                )}</td>
                <td data-label="Цена, USD">
                  <TextInput size="xs" aria-label={`Цена позиции ${i+1}, USD`} inputMode="decimal"
                    maxLength={16} disabled={pending} placeholder={pending ? "" : "0.10"} autoComplete="off"
                    value={pending ? "" : row.priceInput ?? priceText}
                    error={!pending && priceError(row)}
                    onChange={event => {
                      const priceInput = event.currentTarget.value;
                      editLine(i, { priceInput, basis: undefined, fittedPrice: false, cents: lineCents(priceInput, row.qty) ?? 0 });
                    }}
                    onBlur={() => {
                      if (row.priceInput !== undefined && row.qty && !priceError(row)) editLine(i, { priceInput: undefined });
                    }} />
                </td>
                <td data-label="Сумма, USD">
                  {pending || !row.qty || !row.cents || row.cents > MAX_LINE_CENTS ? "—" : (row.cents / 100).toFixed(2)}
                  {valuation && idx !== null && <small>1С · {valuation.source[idx]}</small>}
                </td>
                <td>
                  {!demo && <ActionIcon size="sm" color="red.8" type="button" variant="subtle"
                    aria-label={`Удалить строку ${i+1}`} title="Удалить строку" disabled={pending}
                    onClick={() => changeItems(items.filter((_, n) => n !== i))}>
                    <Trash2 size={15} />
                  </ActionIcon>}
                </td>
              </tr>;
            })}
          </tbody>
          <tfoot>
            <tr>
              <td colSpan={2}>Всего позиций · {items.length}</td>
              <td>{items.reduce((v, r) => v + r.qty, 0)}</td>
              <td>{net}</td>
              <td colSpan={3}>Брутто · {gross} г</td>
              <td colSpan={2}>{pending ? "—" : usd(total)}</td>
            </tr>
          </tfoot>
        </table>
      </fieldset>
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
