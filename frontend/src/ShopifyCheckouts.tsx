import { Fragment, useState } from "react";
import {
  Alert,
  Badge,
  Button,
  Group,
  Loader,
  NativeSelect,
} from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import { CheckoutCharts } from "./CheckoutCharts";
import { openCustomer } from "./customer-api";

type Item = {
  title: string;
  sku: string;
  quantity: number;
  price: string | null;
  line_total: string | null;
};
type Checkout = {
  id: string;
  name: string;
  buyer: string;
  customer_name: string | null;
  customer_id: string | null;
  match: string;
  email: string;
  phone: string;
  items_total: string | null;
  shipping_amount: string | null;
  adjustment: string | null;
  total: string | null;
  project: "fuelparts" | "korean_parts";
  day: string;
  currency: string;
  created_at: string;
  status: string;
  items: Item[];
};
type Page = {
  items: Checkout[];
  total: number;
  synced_through: string | null;
  korean_synced_through: string | null;
  syncing: boolean;
  error: string | null;
};
const statuses = {
  all: "Все",
  open: "Брошена",
  completed: "Оформлена",
  archived: "В архиве",
  conflict: "Проверить совпадение",
};
const projects = { fuelparts: "Fuelparts", korean_parts: "Korean Parts" };
const displayDay = (key: string) =>
  new Date(key + "T00:00:00Z").toLocaleDateString("ru-RU", {
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
const pageSize = 40;
const date = new Intl.DateTimeFormat("ru-RU", {
  dateStyle: "short",
  timeStyle: "short",
  timeZone: "Asia/Seoul",
});

const moneyFormat = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 8,
});

function money(value: string | null, currency: string) {
  if (value == null || value === "" || !Number.isFinite(Number(value)))
    return "—";
  return [moneyFormat.format(Number(value)), currency]
    .filter(Boolean)
    .join(" ");
}

function CheckoutLine({ item, currency }: { item: Item; currency: string }) {
  return (
    <li className="checkout-line">
      <div className="checkout-product">
        {item.sku && <strong>{item.sku}</strong>}
        {item.title && item.title !== item.sku && <span>{item.title}</span>}
        {!item.sku && !item.title && "Товар"}
      </div>
      <div className="checkout-price">
        <span>
          {item.quantity} шт. × {money(item.price, currency)}
        </span>
        <b>{money(item.line_total, currency)}</b>
      </div>
    </li>
  );
}

function CheckoutCard({ cart: c }: { cart: Checkout }) {
  const hasShipping = c.shipping_amount != null;
  const missingShipping =
    c.items_total != null &&
    c.total != null &&
    Number(c.items_total) === Number(c.total)
      ? "Нет расчёта"
      : "Нет данных";
  const lines = c.items.map((item, index) => (
    <CheckoutLine key={index} item={item} currency={c.currency} />
  ));
  return (
    <article className="checkout-card" aria-label={`Корзина ${c.name}`}>
      <header className="checkout-header">
        <div className="checkout-identity">
          <strong>{c.name}</strong>
          <time dateTime={c.created_at}>
            {date.format(new Date(c.created_at))} KST
          </time>
        </div>
        <div className="checkout-context">
          {projects[c.project]}
          <Badge
            size="sm"
            color={
              c.status === "completed"
                ? "teal"
                : c.status === "archived"
                  ? "gray"
                  : "orange"
            }
          >
            {statuses[c.status as keyof typeof statuses]}
          </Badge>
        </div>
      </header>
      <div className="checkout-body">
        <div className="checkout-buyer">
          {c.customer_id ? (
            <a
              href={`/customers/${c.customer_id}`}
              onClick={(e) => {
                if (!e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) {
                  e.preventDefault();
                  openCustomer(c.customer_id!);
                }
              }}
            >
              {c.customer_name || c.buyer || "Карточка клиента"}
            </a>
          ) : (
            <strong>{c.buyer || "Без имени"}</strong>
          )}
          {c.email && <div>{c.email}</div>}
          {c.phone && <div>{c.phone}</div>}
          {c.match === "conflict" && (
            <Badge color="orange">Проверить совпадение</Badge>
          )}
          {c.match === "no_contact" && <span>Нет контактных данных</span>}
        </div>
        <div className="checkout-products">
          {lines.length ? <ul>{lines.slice(0, 3)}</ul> : "Нет данных о товарах"}
          {lines.length > 3 && (
            <details>
              <summary>
                <span>Ещё {lines.length - 3} поз.</span>
                <span>Свернуть</span>
              </summary>
              <ul>{lines.slice(3)}</ul>
            </details>
          )}
        </div>
        <dl className="checkout-totals">
          <div>
            <dt>Товары</dt>
            <dd>{money(c.items_total, c.currency)}</dd>
          </div>
          <div>
            <dt>Доставка</dt>
            <dd>
              {!hasShipping
                ? missingShipping
                : Number(c.shipping_amount) === 0
                  ? "Бесплатно"
                  : money(c.shipping_amount, c.currency)}
            </dd>
          </div>
          {c.adjustment != null && (
            <div>
              <dt>Корректировка</dt>
              <dd>{money(c.adjustment, c.currency)}</dd>
            </div>
          )}
          <div className="checkout-grand-total">
            <dt>{hasShipping ? "С доставкой" : "Итого"}</dt>
            <dd>{money(c.total, c.currency)}</dd>
          </div>
        </dl>
      </div>
    </article>
  );
}

export function ShopifyCheckouts() {
  const [status, setStatus] = useState("all");
  const [page, setPage] = useState(0);
  const [project, setProject] = useState("all");
  const [sort, setSort] = useState("day_amount");
  const [dateOrder, setDateOrder] = useState("desc");
  const [amountOrder, setAmountOrder] = useState("desc");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [charts, setCharts] = useState(false);
  function change(setter: (v: string) => void, value: string) {
    setter(value);
    setPage(0);
  }
  const filters = new URLSearchParams({ status, project });
  if (start) filters.set("start", start);
  if (end) filters.set("end", end);
  const valid = !start || !end || start <= end;
  const list = new URLSearchParams(filters);
  Object.entries({
    sort,
    date_order: dateOrder,
    amount_order: amountOrder,
    offset: String(page * pageSize),
    limit: String(pageSize),
  }).forEach(([k, v]) => list.set(k, v));
  const query = useQuery({
    queryKey: ["shopify-checkouts", list.toString()],
    enabled: valid,
    queryFn: () => api<Page>("/api/shopify/checkouts?" + list),
    refetchInterval: 30_000,
  });
  const data = query.data;
  return (
    <section className="surface settings-card">
      <div className="checkout-toolbar">
        <NativeSelect
          label="Проект"
          value={project}
          onChange={(e) => change(setProject, e.currentTarget.value)}
          data={[
            { value: "all", label: "Все проекты" },
            ...Object.entries(projects).map(([value, label]) => ({
              value,
              label,
            })),
          ]}
        />
        <NativeSelect
          label="Статус"
          value={status}
          onChange={(e) => change(setStatus, e.currentTarget.value)}
          data={Object.entries(statuses).map(([value, label]) => ({
            value,
            label,
          }))}
        />
        <label className="date-filter">
          С даты
          <input
            type="date"
            value={start}
            max={end || undefined}
            onChange={(e) => change(setStart, e.currentTarget.value)}
          />
        </label>
        <label className="date-filter">
          По дату
          <input
            type="date"
            value={end}
            min={start || undefined}
            onChange={(e) => change(setEnd, e.currentTarget.value)}
          />
        </label>
        <Button
          variant={charts ? "light" : "default"}
          aria-expanded={charts}
          onClick={() => setCharts(!charts)}
        >
          {charts ? "Скрыть графики" : "Показать графики"}
        </Button>
      </div>
      {!valid && <Alert color="orange">Начало периода позже окончания.</Alert>}
      {charts && valid && <CheckoutCharts filters={filters.toString()} />}
      <div className="checkout-toolbar">
        <NativeSelect
          label="Сортировка"
          value={sort}
          onChange={(e) => change(setSort, e.currentTarget.value)}
          data={[
            { value: "day_amount", label: "По дням, внутри дня по сумме" },
            { value: "date", label: "По дате и времени" },
            { value: "amount", label: "По сумме за весь период" },
          ]}
        />
        {sort !== "amount" && (
          <NativeSelect
            label="Порядок дат"
            value={dateOrder}
            onChange={(e) => change(setDateOrder, e.currentTarget.value)}
            data={[
              { value: "desc", label: "Сначала новые" },
              { value: "asc", label: "Сначала старые" },
            ]}
          />
        )}
        {sort !== "date" && (
          <NativeSelect
            label="Порядок сумм"
            value={amountOrder}
            onChange={(e) => change(setAmountOrder, e.currentTarget.value)}
            data={[
              { value: "desc", label: "Сначала дорогие" },
              { value: "asc", label: "Сначала дешёвые" },
            ]}
          />
        )}
      </div>
      <small className="muted">
        {[
          project !== "korean_parts" &&
            "Fuelparts · " +
              (data?.synced_through
                ? date.format(new Date(data.synced_through)) + " KST"
                : "ожидание загрузки"),
          project !== "fuelparts" &&
            "Korean Parts · " +
              (data?.korean_synced_through
                ? date.format(new Date(data.korean_synced_through)) + " KST"
                : "ожидание загрузки"),
        ]
          .filter(Boolean)
          .join("  /  ")}
      </small>
      {query.isError && (
        <Alert color="red">
          Не удалось загрузить корзины.{" "}
          <Button variant="subtle" onClick={() => void query.refetch()}>
            Повторить
          </Button>
        </Alert>
      )}
      {project !== "korean_parts" && data?.error && (
        <Alert color="orange" mb="md">
          {data.error === "not_configured"
            ? "Укажите токен Fuelparts в настройках Shopify."
            : data.error === "access"
              ? "Shopify отклонил доступ. Проверьте токен и право на чтение заказов."
              : "Загрузка временно прервана. ERP повторит попытку автоматически."}
        </Alert>
      )}
      {valid && query.isPending && (
        <Loader size="sm" aria-label="Загрузка корзин" />
      )}
      {data && (
        <>
          {data.items.length ? (
            <div className="checkout-list">
              {data.items.map((c, i) => (
                <Fragment key={c.project + ":" + c.id}>
                  {sort === "day_amount" &&
                    c.day !== data.items[i - 1]?.day && (
                      <h3 className="checkout-day">{displayDay(c.day)}</h3>
                    )}
                  <CheckoutCard cart={c} />
                </Fragment>
              ))}
            </div>
          ) : (
            <p>
              {!data.synced_through && !data.error
                ? "Идёт первая загрузка корзин…"
                : "Корзин с таким статусом пока нет."}
            </p>
          )}
          <Group justify="space-between" mt="md">
            <small>
              {data.total
                ? `${Math.min(page * pageSize + 1, data.total)}–${Math.min((page + 1) * pageSize, data.total)} из ${data.total}`
                : "Всего 0"}
            </small>
            <Group gap="xs">
              <Button
                size="xs"
                variant="default"
                disabled={page === 0}
                onClick={() => setPage(page - 1)}
              >
                Назад
              </Button>
              <Button
                size="xs"
                variant="default"
                disabled={(page + 1) * pageSize >= data.total}
                onClick={() => setPage(page + 1)}
              >
                Далее
              </Button>
            </Group>
          </Group>
        </>
      )}
    </section>
  );
}
