import { useEffect, useState } from "react";
import {
  ActionIcon, Alert, Button, Drawer, Group, Loader, NativeSelect, Pagination, TextInput,
} from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ChevronRight, PackageCheck, RefreshCw, Search, X } from "lucide-react";
import { api } from "./api";
import { Ems } from "./Ems";
import "./order-register.css";

type Order = {
  id: string;
  number: string;
  channel: string;
  date: string;
  client: string;
  client_code: string;
  project: string;
  amount: string;
  currency: string;
  currency_name: string;
  country: string;
  country_name: string;
  status: string;
};
type OrderPage = { total: number; orders: Order[] };
type Item = {
  part: string;
  kind: string;
  kind_name: string;
  description: string;
  qty: string;
  price: string;
  amount: string;
  weight_kg: string | null;
  hs: string;
  origin: string;
};
type Detail = Order & {
  posted: boolean;
  closed: boolean;
  returns: boolean;
  carrier: string;
  tracking: string;
  weight_kg: string | null;
  length: string;
  width: string;
  height: string;
  company: string;
  recipient: {
    name: string;
    street: string;
    postal: string;
    region: string;
    city: string;
    phone: string;
    email: string;
  };
  items: Item[];
  payment: string;
  shipping: string;
  discount: string;
  extra: string;
  refunded: string;
  comment: string;
  client_comment: string;
};

const endpoint = "/api/onec-orders";
const numberFormat = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 6 });
const moneyFormat = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 4 });
const display = (s: string) => s || "—";
const currency = (o: Order) => o.currency_name || o.currency;
const total = (o: Order) => [moneyFormat.format(Number(o.amount)), currency(o)].filter(Boolean).join(" ");
const country = (o: Order) => display(o.country_name || o.country);
const measure = (s: string | null) => Number(s) > 0 ? numberFormat.format(Number(s)) : "—";
const orderNumber = (o: Order) => o.channel || o.number;
const day = (s: string) => s.slice(0, 10).split("-").reverse().join(".");
const time = (s: string) => s.slice(11, 16);

function OrderDetails({ order: o, onEms }: { order: Detail; onEms: () => void }) {
  const r = o.recipient;
  const money = (s: string) => moneyFormat.format(Number(s));
  const address = [r.postal, o.country_name || o.country, r.region, r.city, r.street].filter(Boolean).join(", ");
  return (
    <div className="oc-detail">
      <div className="oc-summary">
        <div>
          <strong>{display(o.client)}</strong>
          <span>{[o.client_code, o.project, o.status].filter(Boolean).join(" · ")}</span>
        </div>
        <div className="oc-grand"><span>Итого</span><strong>{total(o)}</strong></div>
        <Button size="sm" color="teal" leftSection={<PackageCheck size={17} />} onClick={onEms}>
          Сформировать EMS
        </Button>
      </div>
      <div className="oc-sections">
        <section>
          <h3>Накладная 1С</h3>
          <dl>
            <dt>Номер</dt><dd>{o.number}</dd>
            <dt>Дата</dt><dd>{day(o.date)} · {time(o.date)}</dd>
            <dt>Канал продаж</dt><dd>{display(o.project)}</dd>
            <dt>Заказ в канале</dt><dd>{display(o.channel)}</dd>
            <dt>Статус</dt><dd>{display(o.status)}</dd>
            <dt>Документ</dt><dd>{o.posted ? "Проведён" : "Не проведён"}{o.closed && " · Закрыт"}</dd>
            <dt>PayPal</dt><dd>{display(o.payment)}</dd>
          </dl>
        </section>
        <section>
          <h3>Получатель</h3>
          <dl>
            <dt>Имя</dt><dd>{display(r.name)}</dd>
            <dt>Компания</dt><dd>{display(o.company)}</dd>
            <dt>Телефон</dt><dd>{display(r.phone)}</dd>
            <dt>Email</dt><dd>{display(r.email)}</dd>
            <dt>Адрес</dt><dd>{display(address)}</dd>
          </dl>
        </section>
        <section>
          <h3>Доставка</h3>
          <dl>
            <dt>Перевозчик</dt><dd>{display(o.carrier)}</dd>
            <dt>Трек-номер</dt><dd>{display(o.tracking)}</dd>
            <dt>Страна</dt><dd>{country(o)}</dd>
            <dt>Вес, кг</dt><dd>{measure(o.weight_kg)}</dd>
            <dt>Д × Ш × В, см</dt><dd>{[o.length, o.width, o.height].map(measure).join(" × ")}</dd>
          </dl>
        </section>
      </div>
      <h3>Товары · {o.items.length}</h3>
      <div className="oc-items">
        <table className="oc-table">
          <thead><tr>
            <th>Артикул / тип</th><th>Наименование</th><th>Код HS / страна</th>
            <th className="oc-num">Вес, кг</th><th className="oc-num">Кол-во</th>
            <th className="oc-num">Цена</th><th className="oc-num">Сумма</th>
          </tr></thead>
          <tbody>
            {o.items.map((item, index) => (
              <tr key={index}>
                <td><b>{display(item.part)}</b><small>{[item.kind, item.kind_name].filter(Boolean).join(" · ")}</small></td>
                <td>{display(item.description)}</td>
                <td>{display(item.hs)}<small>{item.origin}</small></td>
                <td className="oc-num">{measure(item.weight_kg)}</td>
                <td className="oc-num">{numberFormat.format(Number(item.qty))}</td>
                <td className="oc-num">{money(item.price)}</td>
                <td className="oc-num"><b>{money(item.amount)}</b></td>
              </tr>
            ))}
          </tbody>
        </table>
        {!o.items.length && <div className="oc-empty">В накладной нет товаров</div>}
      </div>
      <div className="oc-bottom">
        <div className="oc-notes">
          {o.client_comment && <><h3>Комментарий клиента</h3><p>{o.client_comment}</p></>}
          {o.comment && <><h3>Комментарий 1С</h3><p>{o.comment}</p></>}
          {o.returns && <Alert color="orange">В накладной есть возвраты товаров.</Alert>}
        </div>
        <dl className="oc-totals">
          <dt>Доставка</dt><dd>{money(o.shipping)}</dd>
          <dt>Скидка</dt><dd>{money(o.discount)}</dd>
          <dt>Доплаты</dt><dd>{money(o.extra)}</dd>
          <dt>Возвраты</dt><dd>{money(o.refunded)}</dd>
          <dt>Итого по 1С</dt><dd>{total(o)}</dd>
        </dl>
      </div>
    </div>
  );
}

function OrderCard({ id }: { id: string }) {
  const [ems, setEms] = useState(false);
  const detail = useQuery({
    queryKey: ["onec-order", id],
    queryFn: () => api<Detail>(endpoint + "/" + id),
    retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
  if (ems) return (
    <>
      <Button variant="subtle" mb="sm" size="xs" leftSection={<ArrowLeft size={15} />} onClick={() => setEms(false)}>
        К заказу
      </Button>
      <Ems key={id} admin={false} invoiceId={id} />
    </>
  );
  if (detail.isError) return (
    <Alert color="red">{detail.error.message}
      <Button display="block" mt="sm" size="xs" onClick={() => void detail.refetch()}>Повторить</Button>
    </Alert>
  );
  if (!detail.data) return <div className="oc-empty"><Loader size="sm" /> Загружаем заказ из 1С…</div>;
  return <OrderDetails order={detail.data} onEms={() => setEms(true)} />;
}

export function OnecOrders() {
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(25);
  const [input, setInput] = useState("");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<Order>();
  const { data, isFetching, error, refetch } = useQuery({
    queryKey: ["onec-orders", page, size, search],
    queryFn: () => {
      const params = new URLSearchParams({ page: String(page), page_size: String(size) });
      if (search) params.set("q", search);
      return api<OrderPage>(endpoint + "?" + params);
    },
    retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / size));
  useEffect(() => {
    if (data && page > pages) setPage(pages);
  }, [page, pages, data]);
  const start = (page - 1) * size;
  const reset = () => { setInput(""); setSearch(""); setPage(1); };
  return (
    <section className="oc-list surface" aria-label="Заказы из 1С">
      <div className="oc-toolbar">
        <form onSubmit={(event) => {
          event.preventDefault();
          if (page === 1 && search === input.trim()) void refetch();
          setPage(1);
          setSearch(input.trim());
        }}>
          <TextInput size="sm" placeholder="Номер, клиент или код" title="Номер заказа или накладной, имя или код клиента" aria-label="Поиск заказов"
            maxLength={100} value={input} onChange={(e) => setInput(e.currentTarget.value)}
            leftSection={<Search size={16} />}
            rightSection={(input || search) && <ActionIcon variant="subtle" color="gray" aria-label="Сбросить поиск" onClick={reset}><X size={15} /></ActionIcon>}
          />
          <Button size="sm" type="submit" color="teal">Найти</Button>
        </form>
        <Group gap={10}>
          <span className="oc-source">1С · Расходные накладные</span>
          <Button variant="default" size="sm" leftSection={<RefreshCw size={14} />} loading={isFetching} onClick={() => void refetch()}>Обновить</Button>
        </Group>
      </div>
      {error && <Alert role="alert" color="orange" m="sm">{error.message}</Alert>}
      {!data && isFetching && <div className="oc-empty"><Loader size="sm" /> Загружаем заказы из 1С…</div>}
      {data && <>
        <div className="oc-scroll" key={page + "/" + size + "/" + search}>
          <table className="oc-table oc-register" aria-label="Список заказов">
            <thead><tr>
              <th>Заказ / № 1С</th><th>Дата</th><th>Клиент</th>
              <th className="oc-num">Итого</th><th>Канал продаж</th><th>Страна</th>
              <th>Статус</th><th aria-label="Открыть" />
            </tr></thead>
            <tbody>{data.orders.map((o) => (
              <tr key={o.id} onClick={() => setSelected(o)}>
                <td>
                  <button className="oc-open" type="button" aria-label={"Открыть заказ " + orderNumber(o) + ", " + o.number}
                    onClick={(e) => { e.stopPropagation(); setSelected(o); }}>{orderNumber(o)}</button>
                  {o.channel && o.channel !== o.number && <small>{o.number}</small>}
                </td>
                <td>{day(o.date)}<small>{time(o.date)}</small></td>
                <td><b>{display(o.client)}</b><small>{o.client_code}</small></td>
                <td className="oc-num"><b>{total(o)}</b></td>
                <td>{display(o.project)}</td>
                <td>{country(o)}</td>
                <td>{o.status ? <span className="oc-status">{o.status}</span> : "—"}</td>
                <td><ChevronRight size={15} aria-hidden /></td>
              </tr>
            ))}</tbody>
          </table>
          {!data.orders.length && !error && <div className="oc-empty">
            {search ? "По запросу ничего не найдено" : "В 1С нет доступных заказов"}
            {search && <Button variant="subtle" size="xs" onClick={reset}>Сбросить поиск</Button>}
          </div>}
        </div>
        <div className="oc-pager">
          <span aria-live="polite">{data.orders.length ? (start + 1) + "–" + (start + data.orders.length) : "0"} из {numberFormat.format(data.total)}</span>
          {pages > 1 && <Pagination value={page} total={pages} onChange={setPage} size="sm" color="teal" siblings={1} />}
          <label>На странице
            <NativeSelect aria-label="Заказов на странице" size="xs" value={String(size)} data={["25", "50", "100"]}
              onChange={(e) => { setPage(1); setSize(Number(e.currentTarget.value)); }} />
          </label>
        </div>
      </>}
      <Drawer opened={!!selected} position="right" onClose={() => setSelected(undefined)}
        title={<b>Заказ {selected && orderNumber(selected)}</b>} size="min(1080px, 100vw)"
        closeButtonProps={{ "aria-label": "Закрыть заказ" }}>
        {selected && <OrderCard key={selected.id} id={selected.id} />}
      </Drawer>
    </section>
  );
}
