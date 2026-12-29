import { useEffect, useRef, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import {
  Globe2,
  UserRound,
  ShoppingCart,
  Search,
  PackageCheck,
  Plus,
  Minus,
  X,
  ChevronRight,
  Truck,
  Box,
  Check,
} from "lucide-react";
import {
  shopApi,
  usd,
  label,
  productKey,
  type Product,
  type CartLine,
  type Account,
  type Order,
  type Rate,
} from "./shop-types";
import "./storefront.css";

import { languages, selectShopLanguage, t } from "./shop-language";
const isSoldOut = (p: Product) =>
  !p.available || (p.mode === "quantity" && (p.quantity ?? 0) <= 0);

function availability(p: Product) {
  if (isSoldOut(p)) return t("Sold out");
  if (p.mode === "quantity" && p.quantity !== null) {
    return t("{{quantity}} in stock", {
      quantity: p.quantity.toLocaleString("en-US"),
    });
  }
  return t("In stock");
}

const readCart = (): CartLine[] => {
  try {
    const a = JSON.parse(localStorage.getItem("kp-shop-cart") || "[]");
    return Array.isArray(a)
      ? a.filter(
          (x) => x.product?.number && Number.isInteger(x.qty) && x.qty > 0,
        )
      : [];
  } catch {
    return [];
  }
};
type Action = (job: () => Promise<void>) => Promise<void>;
type Page = "catalog" | "cart" | "account";
const getPage = (): Page =>
  location.hash === "#cart"
    ? "cart"
    : location.hash === "#account"
      ? "account"
      : "catalog";
function App() {
  const [page, setPage] = useState<Page>(getPage),
    [cart, setCart] = useState<CartLine[]>(readCart);
  const [lang, setLang] = useState(() =>
    selectShopLanguage(
      new URLSearchParams(location.search).get("lang") ||
        localStorage.getItem("kp-shop-language") ||
        "en",
    ),
  );
  const [acct, setAcct] = useState<Account | null>(null),
    [msg, setMsg] = useState(""),
    [busy, setBusy] = useState(false);
  const running = useRef(false);
  const refresh = async () => {
    try {
      setAcct(await shopApi<Account>("account"));
    } catch {
      setAcct(null);
    }
  };
  const go = (p: Page) => {
    location.hash = p;
    setPage(p);
    setMsg("");
    window.scrollTo(0, 0);
  };
  const run: Action = async (job) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setMsg("");
    try {
      await job();
    } catch (e) {
      setMsg((e as Error).message);
    } finally {
      running.current = false;
      setBusy(false);
    }
  };
  useEffect(() => {
    const on = () => {
      setPage(getPage());
    };
    window.addEventListener("hashchange", on);
    void refresh();
    return () => window.removeEventListener("hashchange", on);
  }, []);
  useEffect(() => {
    localStorage.setItem("kp-shop-cart", JSON.stringify(cart));
  }, [cart]);
  useEffect(() => {
    const chosen = languages[lang] ? lang : "en";
    localStorage.setItem("kp-shop-language", chosen);
    selectShopLanguage(chosen);
    document.documentElement.dataset.locale = chosen;
    const url = new URL(location.href);
    if (lang !== "en" || url.searchParams.has("lang")) {
      url.searchParams.set("lang", chosen);
      history.replaceState(null, "", url);
    }
  }, [lang]);
  const settle = async (id: string, action: "start" | "sync") => {
    const ticket = sessionStorage.getItem("kp-shop-order-" + id) || "";
    const p = await shopApi<{ state: string; approval_url?: string }>(
      "orders/" + id + "/payment",
      { ticket, action },
    );
    if (p.state === "paid") {
      setCart([]);
      go("account");
      await refresh();
      setMsg(
        "Payment received. Order " +
          id.slice(0, 8).toUpperCase() +
          ". Sign in with your checkout email to view the details.",
      );
    } else if (action === "start" && p.approval_url) {
      location.assign(p.approval_url);
    } else {
      setMsg(
        p.state === "expired"
          ? t("This order expired. Return to your cart for a new quote.")
          : "Payment status: " + label(p.state) + ".",
      );
    }
  };
  useEffect(() => {
    const url = new URL(location.href),
      id = url.searchParams.get("order");
    if (!id) return;
    const returned = url.searchParams.get("paypal") === "return";
    url.searchParams.delete("order");
    url.searchParams.delete("paypal");
    url.searchParams.delete("token");
    url.searchParams.delete("PayerID");
    history.replaceState(null, "", url);
    if (returned) {
      void run(() => settle(id, "sync"));
    } else {
      go("cart");
      setMsg("Payment cancelled. Your cart is saved.");
    }
  }, []);
  const add = (p: Product) => {
    if (isSoldOut(p) || p.price <= 0) return;
    const entry = cart.find((x) => productKey(x.product) === productKey(p)),
      qty = (entry?.qty || 0) + 1;
    if (
      qty > Math.min(p.quantity ?? 100, 100) ||
      cart.reduce((n, x) => n + x.qty, 0) >= 100
    ) {
      setMsg("Available quantity or shipment limit reached.");
      return;
    }
    setCart(
      entry
        ? cart.map((x) => (x === entry ? { product: p, qty } : x))
        : [...cart, { product: p, qty }],
    );
    setMsg(p.number + " added to cart.");
  };
  return (
    <>
      <header className="kp-head">
        <div className="kp-wrap kp-top">
          <a
            className="kp-logo"
            href="#catalog"
            onClick={() => go("catalog")}
            aria-label={t("Korean.parts catalog")}
          >
            <img
              src="/shop/brand/kp-logo-290.webp"
              srcSet="/shop/brand/kp-logo-580.webp 2x"
              width="290"
              height="58"
              alt={t("Korean.parts")}
            />
          </a>
          <div className="kp-tools">
            <label className="kp-language">
              <Globe2 />
              <select
                aria-label={t("Language")}
                value={languages[lang] ? lang : "en"}
                onChange={(e) => setLang(selectShopLanguage(e.target.value))}
              >
                {Object.entries(languages).map(([v, n]) => (
                  <option key={v} value={v}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
            <button onClick={() => go("account")} aria-label={t("My account")}>
              <UserRound />
              <span>{t("My account")}</span>
            </button>
            <button onClick={() => go("cart")} aria-label={t("Shopping cart")}>
              <ShoppingCart />
              <span>{t("Cart")}</span>
              <b>{cart.reduce((n, i) => n + i.qty, 0)}</b>
            </button>
          </div>
        </div>
      </header>
      <main className="kp-wrap kp-main">
        <nav className="kp-crumb">
          <a href="#catalog">{t("Shop")}</a>
          <ChevronRight size={14} />
          {page === "catalog"
            ? t("Parts catalog")
            : page === "cart"
              ? t("Shopping cart")
              : t("My account")}
        </nav>
        {msg && (
          <div className="kp-notice" role="status">
            {msg}
            <button
              aria-label={t("Dismiss message")}
              onClick={() => setMsg("")}
            >
              <X size={15} />
            </button>
          </div>
        )}
        {page === "catalog" ? (
          <Catalog add={add} />
        ) : page === "cart" ? (
          <Checkout
            cart={cart}
            update={setCart}
            acct={acct}
            go={go}
            busy={busy}
            run={run}
            pay={settle}
          />
        ) : (
          <Cabinet
            acct={acct}
            refresh={refresh}
            run={run}
            busy={busy}
            pay={settle}
          />
        )}
      </main>
      <footer>
        <div className="kp-wrap">
          <strong>{t("KOREAN.PARTS")}</strong>
          <a href="#catalog">{t("Parts catalog")}</a>
          <a href="#account">{t("My account")}</a>
          <span>{t("USD · FedEx · PayPal")}</span>
        </div>
      </footer>
    </>
  );
}

function Catalog({ add }: { add: (p: Product) => void }) {
  const [term, setTerm] = useState(""),
    [q, setQ] = useState(""),
    [items, setItems] = useState<Product[]>([]),
    [more, setMore] = useState(false);
  const [cursor, setCursor] = useState<{ after: string; kind: string }>({
      after: "",
      kind: "",
    }),
    [version, retry] = useState(0);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [detail, setDetail] = useState<Product | null>(null);
  const detailRequest = useRef(0);
  useEffect(() => {
    let active = true;
    setBusy(true);
    setError("");
    shopApi<{ items: Product[]; more: boolean }>(
      "catalog?" + new URLSearchParams({ q, ...cursor }),
    )
      .then((x) => {
        if (active) {
          setItems((old) => (cursor.after ? [...old, ...x.items] : x.items));
          setMore(x.more);
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
    };
  }, [q, cursor, version]);
  const lookup = (e: FormEvent) => {
    e.preventDefault();
    setItems([]);
    setMore(false);
    setQ(term.trim());
    setCursor({ after: "", kind: "" });
  };
  const show = async (p: Product) => {
    const v = ++detailRequest.current;
    try {
      const d = await shopApi<Product>(
        "part?" + new URLSearchParams({ number: p.number, kind: p.kind }),
      );
      if (v === detailRequest.current) setDetail(d);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <>
      <section className="kp-hero">
        <div>
          <h1>{t("Korean auto parts")}</h1>
          <p>
            {t(
              "Search the Hyundai, Kia and Renault parts catalog by part number.",
            )}
          </p>
          <form className="kp-search" onSubmit={lookup}>
            <Search />
            <input
              aria-label={t("Part number")}
              placeholder={t("Enter a part number")}
              value={term}
              maxLength={100}
              onChange={(e) => setTerm(e.target.value)}
            />
            <button>{t("Search")}</button>
          </form>
        </div>
        <img
          src="/shop/brand/home-part.webp"
          alt={t("Front headlamp assembly")}
          width="533"
          height="400"
        />
      </section>
      <section className="kp-section">
        <div className="kp-section-head">
          <h2>{q ? t("Search results") : t("Parts catalog")}</h2>
          <span>{t("Prices in USD")}</span>
        </div>
        {error && (
          <p role="alert">
            {error}{" "}
            <button onClick={() => retry((v) => v + 1)}>{t("Retry")}</button>
          </p>
        )}
        <div className="kp-grid-head">
          <span>{t("Part number / description")}</span>
          <span>{t("Availability")}</span>
          <span>{t("Unit price")}</span>
          <span />
        </div>
        {items.map((p) => (
          <article className="kp-result" key={productKey(p)}>
            <div className="kp-result-name">
              <small>{p.kind}</small>
              <button className="kp-part" onClick={() => void show(p)}>
                {p.number}
              </button>
              <span>{p.name || "Automotive part"}</span>
            </div>
            <span className={isSoldOut(p) ? "kp-no" : "kp-yes"}>
              {!isSoldOut(p) && <Check size={15} />} {availability(p)}
            </span>
            <strong>{p.price > 0 ? usd(p.price) : "—"}</strong>
            {!isSoldOut(p) && (
              <button
                className="kp-add"
                disabled={p.price <= 0}
                onClick={() => add(p)}
              >
                <Plus size={16} /> {t("Add")}
                <span> {t("to cart")}</span>
              </button>
            )}
          </article>
        ))}
        {busy && <p role="status">{t("Loading parts…")}</p>}
        {!busy && !error && !items.length && (
          <p>{t("No parts match this number.")}</p>
        )}
        {more && !busy && (
          <button
            className="kp-secondary kp-more"
            onClick={() => {
              const p = items.at(-1)!;
              setCursor({ after: p.number, kind: p.kind });
            }}
          >
            {t("Show more parts")}
          </button>
        )}
      </section>
      {detail && (
        <Detail part={detail} add={add} close={() => setDetail(null)} />
      )}
    </>
  );
}
function Detail({
  part: p,
  add,
  close,
}: {
  part: Product;
  add: (p: Product) => void;
  close: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    ref.current?.showModal();
  }, []);
  return (
    <dialog ref={ref} onCancel={close} className="kp-dialog">
      <button className="kp-close" onClick={close} aria-label={t("Close")}>
        <X />
      </button>
      <small>{p.kind}</small>
      <h2>{p.number}</h2>
      <p>{p.name}</p>
      <dl>
        <dt>{t("Price")}</dt>
        <dd>{p.price > 0 ? usd(p.price) : t("Price unavailable")}</dd>
        <dt>{t("Availability")}</dt>
        <dd>{availability(p)}</dd>
        <dt>{t("Net weight")}</dt>
        <dd>{p.weight ? p.weight + " kg" : "—"}</dd>
        <dt>{t("Dimensions")}</dt>
        <dd>
          {[p.length, p.width, p.height].every(Boolean)
            ? [p.length, p.width, p.height].join(" × ") + " cm"
            : "—"}
        </dd>
      </dl>
      <h3>{t("Compatible models")}</h3>
      <ul>
        {p.models?.map((m, i) => (
          <li key={i}>
            {[m.brand, m.name_en, m.year].filter(Boolean).join(" · ")}
          </li>
        ))}
      </ul>
      {!p.models?.length && <p>{t("No models listed.")}</p>}
      {!isSoldOut(p) && (
        <button
          className="kp-primary"
          disabled={p.price <= 0}
          onClick={() => {
            add(p);
            close();
          }}
        >
          {t("Add to cart")}
        </button>
      )}
    </dialog>
  );
}

type CheckoutProps = {
  cart: CartLine[];
  update: (x: CartLine[]) => void;
  acct: Account | null;
  go: (p: Page) => void;
  busy: boolean;
  run: Action;
  pay: (id: string, action: "start" | "sync") => Promise<void>;
};
function Checkout({ cart, update, acct, go, busy, run, pay }: CheckoutProps) {
  const [dest, setDest] = useState<{
    countries: string[];
    no_postal: string[];
    states: string[];
  }>({ countries: [], no_postal: [], states: [] });
  const [country, setCountry] = useState(""),
    [quote, setQuote] = useState<{
      ticket: string;
      options: Rate[];
      subtotal: number;
    } | null>(null),
    [service, setService] = useState(""),
    [credit, setCredit] = useState(false);
  const [err, setErr] = useState(""),
    [retry, setRetry] = useState(0);
  useEffect(() => {
    shopApi<typeof dest>("destinations")
      .then((x) => {
        setDest(x);
        setErr("");
      })
      .catch((e) => setErr(e.message));
  }, [retry]);
  const names = new Intl.DisplayNames(["en"], { type: "region" }),
    selected = quote?.options.find((o) => o.code === service);
  const subtotal =
      quote?.subtotal ?? cart.reduce((s, l) => s + l.qty * l.product.price, 0),
    total = subtotal + (selected?.freight || 0) + (selected?.duties || 0);
  const form = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.currentTarget));
    await run(async () => {
      if (!quote) {
        const address = Object.fromEntries(
          [
            "country_code",
            "city",
            "address1",
            "address2",
            "state_code",
            "postal_code",
          ].map((k) => [k, f[k] || ""]),
        );
        const data = await shopApi<
          | NonNullable<typeof quote>
          | { ticket: string; options: Rate[]; subtotal: number }
        >("quote", {
          address,
          items: cart.map((x) => ({
            number: x.product.number,
            kind: x.product.kind,
            qty: x.qty,
          })),
        });
        setQuote(data);
        setService(data.options[0]?.code || "");
      } else {
        const data = await shopApi<{ id: string }>("checkout", {
          ticket: quote.ticket,
          service,
          email: f.email,
          name: f.name,
          phone: f.phone,
          use_credit: credit,
        });
        sessionStorage.setItem("kp-shop-order-" + data.id, quote.ticket);
        await pay(data.id, "start");
      }
    });
  };
  const change = (i: number, qty: number) => {
    setQuote(null);
    update(
      cart.flatMap((l, n) => (n !== i ? [l] : qty > 0 ? [{ ...l, qty }] : [])),
    );
  };
  return (
    <>
      <h1>{t("Shopping cart")}</h1>
      {!cart.length ? (
        <section className="kp-section">
          <h2>{t("Your cart is empty")}</h2>
          <button className="kp-primary" onClick={() => go("catalog")}>
            {t("Browse parts")}
          </button>
        </section>
      ) : (
        <div className="kp-checkout">
          <div>
            <section className="kp-section">
              <h2>{t("Your parts")}</h2>
              {cart.map((l, i) => (
                <div className="kp-cart-row" key={productKey(l.product)}>
                  <div>
                    <small>{l.product.kind}</small>
                    <b>{l.product.number}</b>
                    <span>{l.product.name}</span>
                  </div>
                  <div className="kp-step">
                    <button
                      disabled={busy}
                      aria-label={t("Decrease quantity")}
                      onClick={() => change(i, l.qty - 1)}
                    >
                      <Minus size={14} />
                    </button>
                    {l.qty}
                    <button
                      aria-label={t("Increase quantity")}
                      disabled={
                        busy ||
                        l.qty >= Math.min(100, l.product.quantity ?? 100)
                      }
                      onClick={() => change(i, l.qty + 1)}
                    >
                      <Plus size={14} />
                    </button>
                  </div>
                  <b>{usd(l.qty * l.product.price)}</b>
                  <button
                    aria-label={t("Remove item")}
                    onClick={() => change(i, 0)}
                    disabled={busy}
                  >
                    <X size={16} />
                  </button>
                </div>
              ))}
            </section>
            <form className="kp-section kp-form" onSubmit={(e) => void form(e)}>
              <h2>{t("Delivery details")}</h2>
              <fieldset disabled={busy} onChange={() => setQuote(null)}>
                <label>
                  {t("Full name")}
                  <input
                    name="name"
                    autoComplete="name"
                    required
                    maxLength={150}
                  />
                </label>
                <label>
                  {t("Email")}
                  <input
                    name="email"
                    type="email"
                    autoComplete="email"
                    defaultValue={acct?.email}
                    required
                  />
                </label>
                <label>
                  {t("Phone with country code")}
                  <input
                    name="phone"
                    type="tel"
                    placeholder={t("+1 555 123 4567")}
                    autoComplete="tel"
                    required
                  />
                </label>
                <label>
                  {t("Country")}
                  <select
                    required
                    name="country_code"
                    value={country}
                    onChange={(e) => setCountry(e.target.value)}
                  >
                    <option value="">{t("Select country")}</option>
                    {[...dest.countries]
                      .sort((a, b) =>
                        (names.of(a) || a).localeCompare(names.of(b) || b),
                      )
                      .map((c) => (
                        <option value={c} key={c}>
                          {names.of(c)}
                        </option>
                      ))}
                  </select>
                </label>
                <label>
                  {t("City")}
                  <input name="city" autoComplete="address-level2" required />
                </label>
                <label>
                  {t("State / province code")}
                  <input
                    name="state_code"
                    autoComplete="address-level1"
                    required={dest.states.includes(country)}
                  />
                </label>
                <label>
                  {t("Street address")}
                  <input
                    name="address1"
                    autoComplete="address-line1"
                    required
                  />
                </label>
                <label>
                  {t("Apartment / suite (optional)")}
                  <input name="address2" autoComplete="address-line2" />
                </label>
                <label>
                  {t("Postal code")}
                  <input
                    name="postal_code"
                    autoComplete="postal-code"
                    required={!dest.no_postal.includes(country)}
                  />
                </label>
              </fieldset>
              {err && (
                <p role="alert">
                  {err}{" "}
                  <button type="button" onClick={() => setRetry((x) => x + 1)}>
                    {t("Retry")}
                  </button>
                </p>
              )}
              {quote && (
                <>
                  <button
                    type="button"
                    className="kp-secondary"
                    onClick={() => setQuote(null)}
                  >
                    {t("Refresh shipping rates")}
                  </button>
                  <h3>{t("Shipping service")}</h3>
                  {quote.options.map((o) => (
                    <label key={o.code} className="kp-choice">
                      <input
                        type="radio"
                        name="service"
                        checked={o.code === service}
                        onChange={() => setService(o.code)}
                      />
                      <span>
                        <b>{o.name}</b> · {usd(o.freight)}
                        <small>
                          {o.packing.package_count} {t("package(s)")}
                          {o.date ? " · " + o.date : ""}
                          {o.duties ? " · Duties " + usd(o.duties) : ""}
                        </small>
                      </span>
                    </label>
                  ))}
                  {!!acct?.balance && (
                    <label className="kp-choice">
                      <input
                        type="checkbox"
                        checked={credit}
                        onChange={(e) => setCredit(e.target.checked)}
                      />
                      {t("Use account balance (")}
                      {usd(acct.balance)})
                    </label>
                  )}
                </>
              )}
              <button
                className="kp-primary"
                disabled={busy || !dest.countries.length}
              >
                {busy
                  ? t("Please wait…")
                  : !quote
                    ? t("Get shipping rates")
                    : credit && (acct?.balance || 0) >= total
                      ? t("Pay with balance")
                      : t("Continue to PayPal")}
              </button>
            </form>
          </div>
          <aside className="kp-section kp-summary">
            <h2>{t("Order summary")}</h2>
            <dl>
              <dt>{t("Parts")}</dt>
              <dd>{usd(subtotal)}</dd>
              <dt>{t("FedEx delivery")}</dt>
              <dd>{selected ? usd(selected.freight) : t("At checkout")}</dd>
              {!!selected?.duties && (
                <>
                  <dt>{t("Import duties")}</dt>
                  <dd>{usd(selected.duties)}</dd>
                </>
              )}
              {credit && (
                <>
                  <dt>{t("Account credit")}</dt>
                  <dd>−{usd(Math.min(acct?.balance || 0, total))}</dd>
                </>
              )}
            </dl>
            <h3>
              {t("Total")}{" "}
              <b>
                {usd(
                  total - (credit ? Math.min(acct?.balance || 0, total) : 0),
                )}
              </b>
            </h3>
            <small>
              {t(
                "Checkout as a guest. Your orders will be available using your email.",
              )}
            </small>
          </aside>
        </div>
      )}
    </>
  );
}
function Cabinet({
  acct,
  refresh,
  run,
  busy,
  pay,
}: {
  acct: Account | null;
  refresh: () => Promise<void>;
  run: Action;
  busy: boolean;
  pay: CheckoutProps["pay"];
}) {
  const [email, setEmail] = useState(""),
    [code, setCode] = useState(""),
    [sent, setSent] = useState(false),
    [amount, setAmount] = useState("");
  const ref = useRef<string | null>(null);
  return (
    <>
      <h1>{t("My account")}</h1>
      {!acct ? (
        <form
          className="kp-section kp-login"
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => {
              if (sent) {
                await shopApi("account/verify", { email, code });
                await refresh();
              } else {
                await shopApi("account/code", { email });
                setSent(true);
              }
            });
          }}
        >
          <h2>{t("Sign in by email")}</h2>
          <p>
            {t(
              "Use your checkout email to see your orders, shipments and balance.",
            )}
          </p>
          <label>
            {t("Email")}
            <input
              type="email"
              required
              value={email}
              onChange={(e) => {
                setEmail(e.target.value);
                setSent(false);
              }}
            />
          </label>
          {sent && (
            <label>
              {t("Code from your email")}
              <input
                inputMode="numeric"
                autoComplete="one-time-code"
                pattern="[0-9]{8}"
                required
                value={code}
                onChange={(e) => setCode(e.target.value)}
              />
            </label>
          )}
          <button className="kp-primary" disabled={busy}>
            {sent ? t("Sign in") : t("Email me a code")}
          </button>
          {sent && (
            <button type="button" onClick={() => setSent(false)}>
              {t("Request another code")}
            </button>
          )}
        </form>
      ) : (
        <>
          <div className="kp-section-head">
            <span>{acct.email}</span>
            <button
              onClick={() =>
                void run(async () => {
                  await shopApi("account/logout", {});
                  await refresh();
                })
              }
            >
              {t("Sign out")}
            </button>
          </div>
          <section className="kp-section">
            <h2>
              {t("Available balance ·")} {usd(acct.balance)}
            </h2>
            {acct.balance > 0 && (
              <form
                className="kp-inline"
                onSubmit={(e) => {
                  e.preventDefault();
                  void run(async () => {
                    ref.current ??= crypto.randomUUID();
                    await shopApi("account/refunds", {
                      amount: Math.round(Number(amount) * 100),
                      id: ref.current,
                    });
                    ref.current = null;
                    setAmount("");
                    await refresh();
                  });
                }}
              >
                <label>
                  {t("Refund amount (USD)")}
                  <input
                    type="number"
                    step=".01"
                    min=".01"
                    max={acct.balance / 100}
                    value={amount}
                    required
                    onChange={(e) => {
                      setAmount(e.target.value);
                      ref.current = null;
                    }}
                  />
                </label>
                <button disabled={busy}>{t("Request refund")}</button>
              </form>
            )}
            {acct.refunds.map((r) => (
              <p key={r.id}>
                {t("Refund ·")} {usd(r.amount)} · {label(r.state)}
              </p>
            ))}
            {acct.ledger.length > 0 && (
              <details>
                <summary>{t("Balance history")}</summary>
                {acct.ledger.map((e, i) => (
                  <p key={i}>
                    {label(e.reason)} · {usd(e.amount)}
                  </p>
                ))}
              </details>
            )}
          </section>
          <h2>{t("Your orders")}</h2>
          {!acct.orders.length && <p>{t("No orders yet.")}</p>}
          {acct.orders.map((o) => (
            <section className="kp-section" key={o.id}>
              <div className="kp-section-head">
                <h3>
                  {t("Order")} {o.id.slice(0, 8).toUpperCase()}
                </h3>
                <strong>{usd(o.total)}</strong>
              </div>
              <p>
                {new Date(o.created).toLocaleDateString("en")} ·{" "}
                {label(o.state)}
              </p>
              <OrderDetails order={o} />
              {o.state === "awaiting_payment" && (
                <button
                  className="kp-primary"
                  disabled={busy}
                  onClick={() => void run(() => pay(o.id, "start"))}
                >
                  {t("Pay order")}
                </button>
              )}
            </section>
          ))}
        </>
      )}
    </>
  );
}
function OrderDetails({ order: o }: { order: Order }) {
  return (
    <>
      {o.items.map((i) => (
        <div className="kp-order-line" key={productKey(i)}>
          <Box size={16} />
          <span>
            {i.number} · {i.name} × {i.qty}
          </span>
          <b>{label(i.status)}</b>
        </div>
      ))}
      <p>
        <Truck size={16} /> {o.shipping.name} · {usd(o.shipping.freight)}
      </p>
      {o.credit > 0 && (
        <p>
          {t("Account credit used ·")} {usd(o.credit)}
        </p>
      )}
      {o.shipments.map((s) => (
        <p key={s.tracking}>
          <PackageCheck size={16} /> {t("FedEx")}{" "}
          <a
            href={
              "https://www.fedex.com/fedextrack/?trknbr=" +
              encodeURIComponent(s.tracking)
            }
          >
            {s.tracking}
          </a>{" "}
          · {label(s.status)}
        </p>
      ))}
    </>
  );
}
createRoot(document.getElementById("shop")!).render(<App />);
