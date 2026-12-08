import { useEffect, useState, useRef } from "react";
import {
  Button,
  TextInput,
  NativeSelect,
  Alert,
  Checkbox,
} from "@mantine/core";
import { api } from "./api";
import {
  usd,
  type Order,
  type Product,
  type Refund,
  productKey,
} from "./shop-types";
const statuses: Record<string, string> = {
  ordered: "Оформлена",
  processing: "В обработке",
  ready: "Готова",
  shipped: "Отправлена",
  delivered: "Доставлена",
  unavailable: "Нет в наличии",
  paid: "Оплачен",
  awaiting_payment: "Ожидает оплаты",
  capturing: "Проверка платежа",
  expired: "Истёк",
  preparing: "Готовится",
};
const STORE = "/api/store-admin";
type Action = (job: () => Promise<void>) => Promise<void>;
export function StoreAdmin({
  settings,
  isAdmin,
}: {
  settings: boolean;
  isAdmin: boolean;
}) {
  const [msg, setMsg] = useState(""),
    [busy, setBusy] = useState(false);
  const run: Action = async (job) => {
    setBusy(true);
    setMsg("");
    try {
      await job();
    } catch (e) {
      setMsg((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="surface" style={{ padding: 18 }}>
      <p>
        <a href="/shop/" target="_blank" rel="noreferrer">
          Открыть витрину
        </a>
      </p>
      {msg && (
        <Alert color="red" role="alert">
          {msg}
        </Alert>
      )}
      <fieldset style={{ border: 0, padding: 0, minWidth: 0 }} disabled={busy}>
        {settings ? (
          <StockSettings run={run} />
        ) : (
          <Orders run={run} isAdmin={isAdmin} />
        )}
      </fieldset>
    </section>
  );
}
type Stock = Product & { version: number };
function StockSettings({ run }: { run: Action }) {
  const [number, setNumber] = useState(""),
    [kind, K] = useState("MOBS"),
    [item, I] = useState<Stock | null>(null),
    [note, N] = useState("");
  const load = async () =>
    I(
      await api<Stock>(
        STORE + "/stock?" + new URLSearchParams({ number, kind }),
      ),
    );
  return (
    <>
      <h3>Наличие товара</h3>
      <p>
        MOBS по умолчанию в наличии. Renault использует количественный остаток
        из парсинга.
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void run(load);
        }}
        style={{ maxWidth: 480, display: "grid", gap: 10 }}
      >
        <TextInput
          label="Артикул"
          required
          value={number}
          onChange={(e) => {
            setNumber(e.target.value.trim());
            I(null);
            N("");
          }}
        />
        <NativeSelect
          label="Тип"
          data={["MOBS", "RENAULT"]}
          value={kind}
          onChange={(e) => {
            K(e.target.value);
            I(null);
            N("");
          }}
        />
        <Button type="submit">Найти товар</Button>
      </form>
      {item && (
        <form
          style={{ marginTop: 16, maxWidth: 480, display: "grid", gap: 10 }}
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => {
              await api(STORE + "/stock", "PUT", {
                number: item.number,
                kind: item.kind,
                mode: item.mode,
                quantity: item.quantity || 0,
                available: item.available,
                version: item.version,
              });
              await load();
              N("Сохранено");
            });
          }}
        >
          <strong>
            {item.number} · {item.name} · {usd(item.price)}
          </strong>
          <NativeSelect
            label="Учёт наличия"
            value={item.mode}
            data={[
              { value: "status", label: "Есть / нет" },
              { value: "quantity", label: "Точное количество" },
            ]}
            onChange={(e) => I({ ...item, mode: e.target.value })}
          />
          {item.mode === "quantity" ? (
            <TextInput
              type="number"
              label="Доступно к продаже, шт."
              min="0"
              max="100000000000000"
              required
              value={item.quantity ?? 0}
              onChange={(e) => I({ ...item, quantity: Number(e.target.value) })}
            />
          ) : (
            <Checkbox
              label="Есть в наличии"
              checked={item.available}
              onChange={(e) =>
                I({ ...item, available: e.currentTarget.checked })
              }
            />
          )}
          <Button type="submit">Сохранить</Button>
          {note && <span role="status">{note}</span>}
        </form>
      )}
    </>
  );
}
function CreditForm({
  order,
  run,
  reload,
}: {
  order: Order;
  run: Action;
  reload: () => Promise<void>;
}) {
  const [amount, setAmount] = useState(""),
    attempt = useRef<string | null>(null);
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (!window.confirm("Зачислить " + amount + " USD на баланс клиента?"))
          return;
        void run(async () => {
          attempt.current ??= crypto.randomUUID();
          await api(STORE + "/orders/" + order.id + "/credit", "POST", {
            id: attempt.current,
            amount: Math.round(Number(amount) * 100),
          });
          attempt.current = null;
          setAmount("");
          await reload();
        });
      }}
    >
      <TextInput
        label="Неиспользованная сумма, USD"
        type="number"
        step=".01"
        min=".01"
        max={order.total / 100}
        value={amount}
        required
        onChange={(e) => {
          setAmount(e.target.value);
          attempt.current = null;
        }}
      />
      <Button size="xs" type="submit">
        Зачислить на баланс
      </Button>
    </form>
  );
}
function Orders({ run, isAdmin }: { run: Action; isAdmin: boolean }) {
  const [data, setData] = useState<{
      items: Order[];
      more: boolean;
      refunds: Refund[];
    } | null>(null),
    [offset, setOffset] = useState(0),
    [err, setErr] = useState("");
  const load = async () =>
    setData(await api(STORE + "/orders?offset=" + offset));
  useEffect(() => {
    let on = true;
    api<NonNullable<typeof data>>(STORE + "/orders?offset=" + offset)
      .then((v) => {
        if (on) setData(v);
      })
      .catch((e) => {
        if (on) setErr(e.message);
      });
    return () => {
      on = false;
    };
  }, [offset]);
  return (
    <>
      {err && <Alert>{err}</Alert>}
      <Button variant="light" onClick={() => void run(load)}>
        Обновить
      </Button>
      {data?.refunds.map((r) => (
        <details key={r.id}>
          <summary>
            Запрос возврата · {usd(r.amount)} · {r.id.slice(0, 8)}
          </summary>
          <p>Клиент {r.customer_id}</p>
          {isAdmin && (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                const f = new FormData(e.currentTarget);
                void run(async () => {
                  await api(STORE + "/refunds/" + r.id, "PUT", {
                    status: f.get("status"),
                    reference: f.get("ref"),
                  });
                  await load();
                });
              }}
            >
              <NativeSelect
                name="status"
                label="Решение"
                data={[
                  { value: "returned", label: "Возврат выполнен" },
                  {
                    value: "declined",
                    label: "Отклонить и вернуть сумму на баланс",
                  },
                ]}
              />
              <TextInput
                name="ref"
                label="Номер выполненной операции возврата"
              />
              <Button type="submit">Сохранить</Button>
            </form>
          )}
        </details>
      ))}
      {data && !data.items.length && <p>Заказов пока нет.</p>}
      {data?.items.map((o) => (
        <details
          key={o.id}
          style={{ padding: "12px 0", borderBottom: "1px solid #ddd" }}
        >
          <summary>
            <b>{o.id.slice(0, 8).toUpperCase()}</b> · {o.email} · {usd(o.total)}{" "}
            · {statuses[o.state]} ·{" "}
            {new Date(o.created).toLocaleString("ru-RU")}
          </summary>
          <p>
            {Object.values(o.address || {})
              .filter(Boolean)
              .join(" · ")}
          </p>
          <p>
            {o.shipping.name} · {usd(o.shipping.freight)} · Пошлина{" "}
            {usd(o.shipping.duties)} · С баланса {usd(o.credit)}
          </p>
          {o.items.map((i) => (
            <form
              key={productKey(i)}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 10,
                margin: "8px 0",
                flexWrap: "wrap",
              }}
              onSubmit={(e) => {
                e.preventDefault();
                const status = new FormData(e.currentTarget).get("status");
                if (
                  status === "unavailable" &&
                  !window.confirm(
                    "Зачислить стоимость недоступной позиции на баланс клиента?",
                  )
                )
                  return;
                void run(async () => {
                  await api(STORE + "/orders/" + o.id + "/line", "PUT", {
                    number: i.number,
                    kind: i.kind,
                    status,
                  });
                  await load();
                });
              }}
            >
              <span>
                {i.kind} · {i.number} · {i.name} × {i.qty} · {usd(i.price)}
              </span>
              <NativeSelect
                name="status"
                aria-label="Статус позиции"
                disabled={o.state !== "paid" || i.status === "unavailable"}
                defaultValue={i.status}
                data={[
                  "ordered",
                  "processing",
                  "ready",
                  "shipped",
                  "delivered",
                  "unavailable",
                ].map((value) => ({ value, label: statuses[value] }))}
              />
              {o.state === "paid" && i.status !== "unavailable" && (
                <Button type="submit" size="xs">
                  Сохранить
                </Button>
              )}
            </form>
          ))}
          {isAdmin && o.state === "paid" && (
            <CreditForm order={o} run={run} reload={load} />
          )}
          <h4>Отправки FedEx</h4>
          {o.shipments.map((s) => (
            <p key={s.tracking}>
              {s.tracking} · {statuses[s.status]}
            </p>
          ))}
          {o.state === "paid" && (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                const f = new FormData(e.currentTarget);
                void run(async () => {
                  await api(STORE + "/orders/" + o.id + "/shipment", "PUT", {
                    tracking: f.get("tracking"),
                    status: f.get("status"),
                  });
                  await load();
                });
              }}
            >
              <TextInput name="tracking" label="Трек-номер" required />
              <NativeSelect
                name="status"
                label="Статус отправки"
                data={["preparing", "shipped", "delivered"].map((value) => ({
                  value,
                  label: statuses[value],
                }))}
              />
              <Button type="submit" size="xs">
                Сохранить отправку
              </Button>
            </form>
          )}
        </details>
      ))}
      {(offset > 0 || data?.more) && (
        <p>
          <Button disabled={!offset} onClick={() => setOffset(offset - 50)}>
            Назад
          </Button>{" "}
          <Button disabled={!data?.more} onClick={() => setOffset(offset + 50)}>
            Далее
          </Button>
        </p>
      )}
    </>
  );
}
