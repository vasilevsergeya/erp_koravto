export type Product = {
  number: string;
  kind: string;
  name: string;
  price: number;
  quantity: number | null;
  mode: string;
  available: boolean;
  weight: number | null;
  length: number | null;
  width: number | null;
  height: number | null;
  model_count: number;
  models?: { brand: string; name_en: string; year: number | null }[];
};
export type CartLine = { product: Product; qty: number };
export type Rate = {
  code: string;
  name: string;
  freight: number;
  duties: number;
  date: string | null;
  packing: { package_count: number };
};
export type Order = {
  id: string;
  state: string;
  created: string;
  items: {
    number: string;
    kind: string;
    name: string;
    qty: number;
    price: number;
    status: string;
  }[];
  shipping: Rate;
  shipments: { tracking: string; status: string }[];
  total: number;
  credit: number;
  customer_id?: string;
  email?: string;
  address?: Record<string, string>;
};
export type Refund = {
  id: string;
  amount: number;
  state: string;
  customer_id?: string;
};
export type Account = {
  email: string;
  balance: number;
  orders: Order[];
  refunds: Refund[];
  ledger: { amount: number; reason: string; created: string }[];
};
export const usd = (v: number) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(
    v / 100,
  );
export const label = (s: string) =>
  s.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
export const productKey = (p: { number: string; kind: string }) =>
  JSON.stringify([p.kind, p.number]);
export async function shopApi<T>(path: string, body?: unknown): Promise<T> {
  const r = await fetch("/api/shop/" + path, {
    method: body === undefined ? "GET" : "POST",
    credentials: "same-origin",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const result = await r.json();
  if (!r.ok)
    throw new Error(
      typeof result.detail === "string"
        ? result.detail
        : "Request failed. Please try again.",
    );
  return result;
}
