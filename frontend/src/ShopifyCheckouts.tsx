import { Fragment, useState } from "react";
import {
  Alert,
  Badge,
  Button,
  Group,
  Loader,
  NativeSelect,
  Table,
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
            <Table.ScrollContainer minWidth={760}>
              <Table verticalSpacing="sm" highlightOnHover>
                <Table.Thead>
                  <Table.Tr>
                    {[
                      "Корзина",
                      "Проект",
                      "Клиент",
                      "Товары",
                      "Сумма",
                      "Статус",
                    ].map((label) => (
                      <Table.Th key={label}>{label}</Table.Th>
                    ))}
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {data.items.map((c, i) => (
                    <Fragment key={c.project + ":" + c.id}>
                      {sort === "day_amount" &&
                        c.day !== data.items[i - 1]?.day && (
                          <Table.Tr className="checkout-day">
                            <Table.Td colSpan={6}>{displayDay(c.day)}</Table.Td>
                          </Table.Tr>
                        )}
                      <Table.Tr>
                        <Table.Td>
                          <b>{c.name}</b>
                          <div className="muted">
                            {date.format(new Date(c.created_at))}
                          </div>
                        </Table.Td>
                        <Table.Td>{projects[c.project]}</Table.Td>
                        <Table.Td>
                          {c.customer_id ? (
                            <a
                              href={`/customers/${c.customer_id}`}
                              onClick={(e) => {
                                if (
                                  !e.metaKey &&
                                  !e.ctrlKey &&
                                  !e.shiftKey &&
                                  !e.altKey
                                ) {
                                  e.preventDefault();
                                  openCustomer(c.customer_id!);
                                }
                              }}
                            >
                              {c.customer_name || c.buyer || "Карточка клиента"}
                            </a>
                          ) : (
                            c.buyer || "Без имени"
                          )}
                          {c.email && <div>{c.email}</div>}
                          {c.phone && <div>{c.phone}</div>}
                          {c.match === "conflict" && (
                            <Badge color="orange">Проверить совпадение</Badge>
                          )}
                          {c.match === "no_contact" && (
                            <small>Нет контактных данных</small>
                          )}
                        </Table.Td>
                        <Table.Td>
                          {c.items.length ? (
                            <details>
                              <summary style={{ cursor: "pointer" }}>
                                {c.items[0].sku || c.items[0].title || "Товар"}
                                {c.items.length > 1
                                  ? ` и ещё ${c.items.length - 1}`
                                  : ` × ${c.items[0].quantity}`}
                              </summary>
                              <ul>
                                {c.items.map((item, i) => (
                                  <li key={i}>
                                    {[item.sku, item.title]
                                      .filter(Boolean)
                                      .join(" · ")}{" "}
                                    × {item.quantity}
                                    {item.price != null &&
                                      ` · ${item.price} ${c.currency}/шт.`}
                                  </li>
                                ))}
                              </ul>
                            </details>
                          ) : (
                            "—"
                          )}
                        </Table.Td>
                        <Table.Td style={{ whiteSpace: "nowrap" }}>
                          {c.total == null ? "—" : c.total + " " + c.currency}
                        </Table.Td>
                        <Table.Td>
                          <Badge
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
                        </Table.Td>
                      </Table.Tr>
                    </Fragment>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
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
