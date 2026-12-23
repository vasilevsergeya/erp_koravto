import { useState, type ReactNode } from "react";
import { Alert, Button, Loader, TextInput } from "@mantine/core";
import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { RefreshCw, Search } from "lucide-react";
import { api } from "./api";
import { kinds } from "./CustomerMarks";
import { segments } from "./Customers";
import { requestStatuses } from "./Procurement";
import { MediaDirectory } from "./MediaDirectory";
import "./directories.css";

export const directoryPaths = {
  partTypes: "/directories/part-types",
  carBrands: "/directories/brands",
  partMedia: "/directories/media",
  customerTypes: "/directories/customer-types",
  customerSegments: "/directories/customer-segments",
  customerTags: "/directories/customer-tags",
  salesChannels: "/directories/sales-channels",
  orderStatuses: "/directories/order-statuses",
  procurementStatuses: "/directories/procurement-statuses",
  requestStatuses: "/directories/request-statuses",
  currencies: "/directories/currencies",
} as const;

type DirectoryPage = keyof typeof directoryPaths;
export function isDirectory(page: string): page is DirectoryPage {
  return Object.hasOwn(directoryPaths, page);
}

type Rows = readonly (readonly (string | number)[])[];
type ListProps = { headings: string[]; rows: Rows; note?: string; refresh?: ReactNode };

function DirectoryList({ headings, rows, note, refresh }: ListProps) {
  const [query, setQuery] = useState("");
  const q = query.trim().toLowerCase();
  const shown = q ? rows.filter(row => row.some(value => String(value).toLowerCase().includes(q))) : rows;
  return <section className="surface directory-list">
    <div className="directory-tools">
      <TextInput type="search" aria-label="Поиск по справочнику" placeholder="Поиск по справочнику"
        value={query} onChange={e => setQuery(e.currentTarget.value)} leftSection={<Search size={16} />} />
      <span role="status">{q ? `Найдено ${shown.length} из ${rows.length}` : `Всего записей · ${rows.length}`}</span>
      {refresh}
    </div>
    {note && <p className="directory-note">{note}</p>}
    {shown.length ? <div className="directory-table">
      <table>
        <thead><tr>{headings.map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{shown.map(row => <tr key={row[0]}>
          {row.map((cell, i) => <td key={headings[i]}>{cell}</td>)}
        </tr>)}</tbody>
      </table>
    </div> : <p className="directory-empty">{q ? "Ничего не найдено" : "В справочнике пока нет записей"}</p>}
  </section>;
}

type DataSet<T> = {
  result: UseQueryResult<T, Error>;
  headings: string[];
  rows: (data: T) => Rows;
  note?: string;
};

function RemoteList<T>({ result, headings, rows, note }: DataSet<T>) {
  const refresh = <Button size="xs" variant="default" loading={result.isFetching}
    leftSection={<RefreshCw size={14} />} onClick={() => void result.refetch()}>Обновить</Button>;
  if (result.isPending) return <div className="loading"><Loader aria-label="Загрузка" /></div>;
  if (result.isError) return <Alert color="red" title="Не удалось загрузить справочник">
    <p>{result.error.message}</p>{refresh}</Alert>;
  return <DirectoryList headings={headings} rows={rows(result.data)} note={note} refresh={refresh} />;
}

function PartTypes() {
  const result = useQuery({
    queryKey: ["nomenclature", "types"],
    queryFn: () => api<{ items: string[] }>("/api/nomenclature/types"),
    staleTime: 30_000,
  });
  return <RemoteList result={result} headings={["Код типа номенклатуры"]} rows={d => d.items.map(code => [code])} />;
}

function CarBrands() {
  const result = useQuery({
    queryKey: ["nomenclature", "models"],
    queryFn: () => api<{ items: { brand: string }[] }>("/api/nomenclature/models"),
    staleTime: 30_000,
  });
  return <RemoteList result={result} headings={["Марка автомобиля", "Моделей"]} rows={d => {
    const counts = new Map<string, number>();
    for (const { brand } of d.items) {
      if (brand) counts.set(brand, (counts.get(brand) ?? 0) + 1);
    }
    return Array.from(counts.entries());
  }} />;
}

function CustomerTags() {
  const result = useQuery({
    queryKey: ["customers", "directory-tags"],
    queryFn: () => api<{ items: { name: string; count: number }[] }>("/api/directories/customer-tags"),
  });
  return <RemoteList result={result} headings={["Тег", "Клиентов"]} rows={d => d.items.map(tag => [tag.name, tag.count])} />;
}

function OrderOptions({ channels }: { channels: boolean }) {
  const result = useQuery({
    queryKey: ["directories", "order-filters"],
    queryFn: () => api<{ projects: string[]; statuses: string[] }>("/api/directories/order-filters"),
    staleTime: 60_000,
    retry: false,
  });
  return <RemoteList result={result} headings={[channels ? "Канал продаж" : "Статус заказа покупателя"]}
    note="Значения из фильтров заказов 1С" rows={d => (channels ? d.projects : d.statuses).map(name => [name])} />;
}

function ProcurementStatuses() {
  const result = useQuery({
    queryKey: ["directories", "procurement-statuses"],
    queryFn: () => api<{ items: { name: string; description: string }[] }>("/api/directories/procurement-statuses"),
    staleTime: Infinity,
  });
  return <RemoteList result={result} headings={["Статус закупки", "Когда применяется"]}
    rows={d => d.items.map(item => [item.name, item.description])} />;
}

type Rate = { code: string; per_usd: string | null; as_of: string | null };
function Currencies() {
  const result = useQuery({
    queryKey: ["directories", "currencies"],
    queryFn: () => api<{ items: Rate[] }>("/api/directories/currencies"),
    staleTime: 60_000,
  });
  const locale = useTranslation().i18n.language;
  const names = new Intl.DisplayNames([locale], { type: "currency" });
  return <RemoteList result={result} headings={["Код", "Валюта", "За 1 USD", "Дата курса"]}
    note="Курсы для оформления отправлений FedEx и EMS. Прочерк означает, что свежего курса нет."
    rows={d => d.items.map(rate => [
      rate.code, names.of(rate.code) ?? rate.code,
      rate.per_usd ? Number(rate.per_usd).toLocaleString(locale, { maximumSignificantDigits: 12 }) : "—",
      rate.code === "USD" ? "Базовая валюта" : rate.as_of?.split("-").reverse().join(".") ?? "—",
    ])} />;
}

export function Directory({ page }: { page: DirectoryPage }) {
  const { t } = useTranslation("customers");
  switch (page) {
    case "partTypes": return <PartTypes />;
    case "carBrands": return <CarBrands />;
    case "partMedia": return <MediaDirectory />;
    case "customerTypes": return <DirectoryList headings={["Тип клиента"]} rows={Object.values(kinds).map(name => [name])} />;
    case "customerSegments": return <DirectoryList headings={["Сегмент клиента"]} rows={segments.map(key => [t(key)])} />;
    case "customerTags": return <CustomerTags />;
    case "salesChannels":
    case "orderStatuses": return <OrderOptions channels={page === "salesChannels"} />;
    case "procurementStatuses": return <ProcurementStatuses />;
    case "requestStatuses": return <DirectoryList headings={["Статус заявки", "Когда применяется"]} rows={Object.values(requestStatuses)} />;
    case "currencies": return <Currencies />;
  }
}
