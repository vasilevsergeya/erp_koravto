import { useState } from "react";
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
  total: string;
  currency: string;
  created_at: string;
  status: string;
  items: Item[];
};
type Page = {
  items: Checkout[];
  total: number;
  synced_through: string | null;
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
const pageSize = 40;
const date = new Intl.DateTimeFormat("ru-RU", {
  dateStyle: "short",
  timeStyle: "short",
  timeZone: "Asia/Seoul",
});

export function ShopifyCheckouts() {
  const [status, setStatus] = useState("all");
  const [page, setPage] = useState(0);
  const query = useQuery({
    queryKey: ["shopify-checkouts", status, page],
    queryFn: () =>
      api<Page>(
        `/api/shopify/checkouts?status=${status}&offset=${page * pageSize}&limit=${pageSize}`,
      ),
    refetchInterval: 30_000,
  });
  const data = query.data;
  return (
    <section className="surface settings-card">
      <Group justify="space-between" align="end" mb="md">
        <NativeSelect
          label="Статус"
          value={status}
          onChange={(e) => {
            setStatus(e.currentTarget.value);
            setPage(0);
          }}
          data={Object.entries(statuses).map(([value, label]) => ({
            value,
            label,
          }))}
        />
        <small className="muted">
          {data?.synced_through
            ? `Fuelparts · Обновлено ${date.format(new Date(data.synced_through))} KST`
            : "Fuelparts"}
          {data?.syncing && " · Идёт загрузка"}
        </small>
      </Group>
      {query.isError && (
        <Alert color="red">
          Не удалось загрузить корзины.{" "}
          <Button variant="subtle" onClick={() => void query.refetch()}>
            Повторить
          </Button>
        </Alert>
      )}
      {data?.error && (
        <Alert color="orange" mb="md">
          {data.error === "not_configured"
            ? "Укажите токен Fuelparts в настройках Shopify."
            : data.error === "access"
              ? "Shopify отклонил доступ. Проверьте токен и право на чтение заказов."
              : "Загрузка временно прервана. ERP повторит попытку автоматически."}
        </Alert>
      )}
      {query.isPending && <Loader size="sm" aria-label="Загрузка корзин" />}
      {data && (
        <>
          {data.items.length ? (
            <Table.ScrollContainer minWidth={760}>
              <Table verticalSpacing="sm" highlightOnHover>
                <Table.Thead>
                  <Table.Tr>
                    {["Корзина", "Клиент", "Товары", "Сумма", "Статус"].map(
                      (label) => (
                        <Table.Th key={label}>{label}</Table.Th>
                      ),
                    )}
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {data.items.map((c) => (
                    <Table.Tr key={c.id}>
                      <Table.Td>
                        <b>{c.name}</b>
                        <div className="muted">
                          {date.format(new Date(c.created_at))}
                        </div>
                      </Table.Td>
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
                        {c.total} {c.currency}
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
