// Line totals use integer USD cents. Keep the existing precision for manual
// and 1C prices. A fitted price is always rounded to whole cents.
export const MIN_UNIT_CENTS = 10;
export const MAX_LINE_CENTS = 999_999_999;
const MICROS_PER_CENT = 10_000;
const validQty = (qty: number) => Number.isInteger(qty) && qty > 0 && qty <= 9_999_999;

function decimal(text: string, places: number) {
  const raw = text.trim();
  if (!/^\d{0,9}(?:[.,]\d{0,6})?$/.test(raw) || !/\d/.test(raw)) return;
  const [whole, fraction = ""] = raw.split(/[.,]/);
  if (fraction.length <= places) return Number(whole + fraction.padEnd(places, "0"));
}

export function parseCents(text: string) {
  return decimal(text, 2);
}

function unitMicros(text: string) {
  const value = decimal(text, 6);
  if (value !== undefined && value >= MIN_UNIT_CENTS * MICROS_PER_CENT &&
      value <= MAX_LINE_CENTS * MICROS_PER_CENT) return value;
}

export const validUnit = (text: string) => unitMicros(text) !== undefined;

// Products can exceed Number.MAX_SAFE_INTEGER even with valid API inputs.
function multiplyDivide(value: number, factor: number, divisor: number) {
  const d = BigInt(divisor);
  return Number((BigInt(value) * BigInt(factor) + d / 2n) / d);
}

export function lineCents(text: string, qty: number) {
  const unit = unitMicros(text);
  if (unit === undefined || !validQty(qty)) return;
  const cents = multiplyDivide(unit, qty, MICROS_PER_CENT);
  if (cents <= MAX_LINE_CENTS) return cents;
}

export function resizeLine(cents: number, qty: number, newQty: number) {
  if (!validQty(qty) || !validQty(newQty)) return 0;
  return multiplyDivide(cents, newQty, qty);
}

export function formatUnit(cents: number, qty: number) {
  if (!validQty(qty)) return "";
  const digits = String(multiplyDivide(cents, MICROS_PER_CENT, qty)).padStart(7, "0");
  return digits.slice(0, -6) + "." + digits.slice(-6).replace(/0{1,4}$/, "");
}

type Amount = { qty: number; cents: number; fittedPrice?: boolean };
type Fit = { cents: number[]; error?: never } | { error: string; cents?: never };

// Keep the exact line value and show the difference from the rounded unit
// price separately. Use the same half-up rounding as the carrier request.
export function fittedUnit(cents: number, qty: number) {
  const unit = validQty(qty) ? multiplyDivide(cents, 1, qty) : 0;
  return { unit, adjustment: cents - unit * qty };
}

export function adjustmentText(cents: number) {
  return `Поправка ${cents > 0 ? "+" : "−"}${(Math.abs(cents) / 100).toFixed(2)} USD`;
}

export function fitCustoms(items: Amount[], targetCents: number): Fit {
  if (!items.length || items.some(row => !validQty(row.qty) ||
      !Number.isSafeInteger(row.cents) || row.cents < 0 || row.cents > MAX_LINE_CENTS)) {
    return { error: "Проверьте количество и цены товаров." };
  }
  const minimum = items.map(row => row.qty * MIN_UNIT_CENTS);
  const lower = minimum.reduce((sum, value) => sum + value, 0);
  if (!Number.isSafeInteger(targetCents) || targetCents < lower) {
    return { error: `Минимальная сумма — ${(lower / 100).toFixed(2)} USD (0,10 USD за штуку).` };
  }
  if (targetCents === lower) return { cents: minimum };
  // A rounded-up neighbour can overtake the original maximum. Fitting the
  // same declaration twice must not bounce the odd cent between two rows.
  if (items.every((row, i) => row.fittedPrice && row.cents >= minimum[i]) &&
      items.reduce((sum, row) => sum + row.cents, 0) === targetCents) {
    return { cents: items.map(row => row.cents) };
  }
  let basis = items.reduce((sum, row) => sum + BigInt(row.cents), 0n);
  if (!basis) return { error: "Укажите цену хотя бы одного товара для распределения." };

  // Order by unit price, breaking ties in favour of the first invoice row.
  const rows = items.map(({ qty, cents }, i) => ({ i, qty: BigInt(qty), amount: BigInt(cents) }));
  rows.sort((a, b) => Number(a.amount * b.qty - b.amount * a.qty) || b.i - a.i);
  const highest = rows.pop()!;
  const cents = minimum.slice();
  let remaining = targetCents;
  // Freeze any rows hitting the lower bound and rescale the rest.
  while (rows.length && rows[0].amount * BigInt(remaining) < basis * BigInt(minimum[rows[0].i])) {
    const row = rows.shift()!;
    remaining -= minimum[row.i];
    basis -= row.amount;
  }

  // Round the price of one piece, then multiply back by its quantity. Reserve
  // the minimum on the most expensive product even near the lower bound.
  let balance = remaining;
  const roundUp: { i: number; fraction: bigint; qty: bigint }[] = [];
  for (const { i, amount, qty } of rows) {
    const scaled = amount * BigInt(remaining);
    const divisor = basis * qty;
    cents[i] = Number(scaled / divisor * qty);
    balance -= cents[i];
    const fraction = scaled % divisor;
    if (2n * fraction >= divisor) roundUp.push({ i, fraction, qty });
  }
  roundUp.sort((a, b) => Number(b.fraction * a.qty - a.fraction * b.qty));
  for (const { i, qty } of roundUp) {
    if (balance - Number(qty) < minimum[highest.i]) continue;
    cents[i] += Number(qty);
    balance -= Number(qty);
  }
  cents[highest.i] = balance;
  if (cents.some(value => value > MAX_LINE_CENTS)) {
    return { error: "Сумма строки превышает 9 999 999,99 USD. Уменьшите Customs value." };
  }
  return { cents };
}
