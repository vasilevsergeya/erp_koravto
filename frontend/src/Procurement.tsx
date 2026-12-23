import { useReloadPosition } from "./reloadPosition";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Loader, Modal, Tooltip } from "@mantine/core";
import {
  ArrowLeft,
  FileSpreadsheet,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Truck,
  X,
} from "lucide-react";
import { api, ApiError, downloadFile, type User } from "./api";
import { PurchaseStatus, type PurchaseProgress } from "./ProcurementProgress";
import "./procurement.css";

const root = "/api/procurement";
const money = (n: number) => n.toLocaleString("ru-RU") + " ₩";
const date = (v: string) => v.split("-").reverse().join(".");
const day = (offset = 0) =>
  new Date(Date.now() + 3600000 * (9 + 24 * offset)).toISOString().slice(0, 10);
const idLabel = (id: number) => "ЗП-" + String(id).padStart(4, "0");
const emptySupplier = {
  kind: "Основной поставщик",
  phone: "",
  contact: "",
  city: "",
  address: "",
  brand: "",
  method: "По счёту",
  pay: "Перевод",
  payments: 0,
  invoices: 0,
  refunds: 0,
  credits: 0,
};
const mobsBrands = ["Hyundai", "Kia"] as const;
type ProductType = { code: string; name: string };
type Vendor = {
  id: number;
  version: number;
  name: string;
  onec_id: string | null;
  onec?: {
    code: string;
    first_name: string;
    last_name: string;
    address1: string;
    phones: string[];
    notes: string;
    product_types?: ProductType[] | null;
  };
  details: typeof emptySupplier & { mobs_brands?: (typeof mobsBrands)[number][] };
  requests: number;
  received_value: number;
  unpriced: number;
};
type Header = { buyer: string; phone: string; brand: string; vendor: string };
type Directory = {
  items: Vendor[];
  defaults: Partial<Header>;
  onec_error?: string;
  allow_request_deletion?: boolean;
};
const productTypes = (v?: Vendor) =>
  v?.onec?.product_types?.filter((t) => t.code) ?? [];
const isMobs = (t: ProductType) =>
  [t.code, t.name].some((value) => value.trim().toUpperCase() === "MOBS");
const hasMobs = (v?: Vendor) => productTypes(v).some(isMobs);
const suppliedBrands = (v: Vendor) => v.details.mobs_brands ?? mobsBrands;
const mobsLabel = (v: Vendor) =>
  `MOBS (${suppliedBrands(v).join(", ") || "поставка отключена"})`;
const typeLabel = (v: Vendor, t: ProductType) =>
  isMobs(t) ? mobsLabel(v) : t.name || t.code;
const typeNames = (v: Vendor) =>
  productTypes(v)
    .map((t) => typeLabel(v, t))
    .join(", ");
const selectable = (v: Vendor) =>
  productTypes(v).some((t) => !isMobs(t) || suppliedBrands(v).length > 0);
function typeHint(v?: Vendor) {
  if (!v?.onec_id) return "Для подбора выберите поставщика из 1С.";
  if (!v.onec) return "Поставщик недоступен. Обновите список из 1С.";
  if (!v.onec.product_types)
    return "Для подбора по типам товаров обновите расширение «Коравто» в 1С.";
  if (!productTypes(v).length)
    return "В 1С откройте карточку контрагента, заполните «Типы товаров поставщика» и запишите изменения.";
  if (!selectable(v))
    return "Поставка MOBS отключена. Выберите Hyundai или Kia в «Условиях закупки в ERP» в карточке поставщика.";
  return "";
}
type Totals = {
  asked: number;
  promised: number;
  refused: number;
  received: number;
};
type Part = {
  part: string;
  kind: string;
  name: string;
  invoice: string;
  number: string;
  price: number | null;
};
type Line = Part & Totals & { id: number };
type Doc = {
  id: number;
  version: number;
  supplier_id: number;
  day: string;
  due: string;
  owner: string;
  header: Header;
  stage: string;
  status_updates?: {
    number: string;
    state: "pending" | "failed" | "synced" | "obsolete";
    error: string;
  }[];
  lines: Line[];
};
type RecordRow = Doc &
  Totals & {
    supplier: string;
    orders: number;
    total: number;
    amount: number;
    unpriced: number;
  };
type Available = Part & {
  mobs_brands?: (typeof mobsBrands)[number][];
  qty: number;
  free: number;
  blocked: string;
  declined: number[];
  history: (Totals & { supplier: string; id: number; stage: string })[];
};
type Invoice = {
  id: string;
  number: string;
  client: string;
  status: string;
  procurement?: PurchaseProgress | null;
  date: string;
  channel: string;
  project: string;
  amount: string;
  currency: string;
  currency_name: string;
};
type Order = Invoice & { lines: Available[]; excluded_count: number };
type Selection = Part & { asked: number };
type SelectionMap = Map<string, Selection>;
const groupKey = (v: Part) => JSON.stringify([v.part, v.kind]);
const rowKey = (v: Part) => v.invoice + groupKey(v);
const sum = <T,>(rows: T[], fn: (v: T) => number) =>
  rows.reduce((s, v) => s + fn(v), 0);
const amount = (rows: Selection[]) =>
  rows.some((v) => !v.price)
    ? "—"
    : money(sum(rows, (v) => v.asked * (v.price || 0)));
function totals(rows: Line[]): Totals {
  return {
    asked: sum(rows, (r) => r.asked),
    promised: sum(rows, (r) => r.promised),
    refused: sum(rows, (r) => r.refused),
    received: sum(rows, (r) => r.received),
  };
}
export const requestStatuses = {
  draft: ["Черновик", "Заявка создана, отправка ещё не отмечена."],
  waiting: ["Ждём ответа", "Отправка отмечена, ответа поставщика пока нет."],
  answered: ["Есть ответ", "Поставщик подтвердил количество или частично отказал. Приёмка ещё не началась."],
  refused: ["Отказ", "Поставщик отказал по всей заявке."],
  partial: ["Частичная поставка", "Получена часть запрошенного количества."],
  received: ["Получено", "Получено всё запрошенное количество."],
  cancelled: ["Отменена", "Заявка отменена и больше не учитывается в закупках."],
} as const;
function status(stage: string, t: Totals) {
  if (stage === "draft") return requestStatuses.draft[0];
  if (stage === "cancelled") return requestStatuses.cancelled[0];
  if (t.refused === t.asked) return requestStatuses.refused[0];
  if (t.received === t.asked) return requestStatuses.received[0];
  if (t.received) return requestStatuses.partial[0];
  if (t.promised || t.refused) return requestStatuses.answered[0];
  return requestStatuses.waiting[0];
}
function Badge({ stage, values }: { stage: string; values: Totals }) {
  const name = status(stage, values);
  return (
    <span className="pr-status" data-status={name}>
      {name}
    </span>
  );
}
function Notice({ error }: { error: unknown }) {
  return error ? (
    <Alert color="red" role="alert">
      {error instanceof Error ? error.message : String(error)}
    </Alert>
  ) : null;
}
function useAction() {
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const run = async (fn: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setError(undefined);
    try {
      await fn();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  return { error, busy, run };
}
function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="pr-field">
      <span>{label}</span>
      {children}
    </label>
  );
}
function VendorTypes({
  vendor,
  refresh,
  loading,
}: {
  vendor: Vendor;
  refresh?: () => void;
  loading?: boolean;
}) {
  const types = productTypes(vendor);
  return (
    <section className="pr-vendor-types" aria-label="Типы номенклатуры">
      <div className="pr-tools">
        <h4>Типы номенклатуры</h4>
        {refresh ? (
          <Button
            type="button"
            size="xs"
            variant="subtle"
            loading={loading}
            onClick={refresh}
            leftSection={<RefreshCw size={14} />}
          >
            Обновить из 1С
          </Button>
        ) : (
          <small>Настраиваются в 1С</small>
        )}
      </div>
      {types.length ? (
        <ul>
          {types.map((t) => (
            <li key={t.code} title={"Код в 1С · " + t.code}>
              {refresh ? typeLabel(vendor, t) : t.name || t.code}
            </li>
          ))}
        </ul>
      ) : (
        <small className="pr-warning">
          {vendor.onec?.product_types
            ? "Не указаны в 1С. Заполните «Типы товаров поставщика» в карточке контрагента."
            : typeHint(vendor)}
        </small>
      )}
    </section>
  );
}
function VendorEdit({
  vendor,
  onClose,
  onSave,
}: {
  vendor?: Vendor;
  onClose: () => void;
  onSave: (id: number) => Promise<void>;
}) {
  const { busy, run, error } = useAction();
  const linked = !!vendor?.onec_id;
  const values = vendor?.details || emptySupplier;
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    void run(async () => {
      const saved = await api<{ id: number }>(
        root + "/suppliers" + (vendor ? "?supplier_id=" + vendor.id : ""),
        "POST",
        {
          ...Object.fromEntries(form),
          ...(hasMobs(vendor) && { mobs_brands: form.getAll("mobs_brands") }),
          version: vendor?.version || 0,
        },
      );
      await onSave(saved.id);
    });
  }
  const field = (
    name: keyof typeof emptySupplier,
    label: string,
    choices?: string[],
  ) => (
    <Field label={label}>
      {choices ? (
        <select name={name} defaultValue={values[name]}>
          {choices.map((v) => (
            <option key={v}>{v}</option>
          ))}
        </select>
      ) : typeof values[name] === "number" ? (
        <input
          type="number"
          min="0"
          max="1000000000000"
          required
          name={name}
          defaultValue={values[name]}
        />
      ) : (
        <input
          name={name}
          defaultValue={values[name]}
          maxLength={name === "brand" ? 120 : 250}
        />
      )}
    </Field>
  );
  return (
    <Modal
      opened
      onClose={onClose}
      title={
        linked
          ? "Условия закупки в ERP"
          : vendor
            ? "Изменить поставщика"
            : "Новый поставщик"
      }
      size="lg"
      centered
    >
      <form onSubmit={submit} className="pr">
        {vendor?.onec_id && <VendorTypes vendor={vendor} />}
        {vendor && hasMobs(vendor) && (
          <fieldset className="pr-mobs">
            <legend>Марки для поставки MOBS</legend>
            <div className="pr-tools">
              {mobsBrands.map((brand) => (
                <label key={brand}>
                  <input
                    type="checkbox"
                    name="mobs_brands"
                    value={brand}
                    defaultChecked={suppliedBrands(vendor).includes(brand)}
                  />
                  {brand}
                </label>
              ))}
            </div>
            <small>
              В подбор попадут детали, совместимые хотя бы с одной отмеченной
              маркой. Снимите обе галочки, чтобы исключить MOBS.
            </small>
          </fieldset>
        )}
        <div className="pr-fields">
          <Field label="Название">
            <input
              required
              name="name"
              readOnly={linked}
              defaultValue={vendor?.name.slice(0, 120)}
              maxLength={120}
            />
          </Field>
          {field("kind", "Тип поставщика", [
            "Основной поставщик",
            "Второй поставщик",
            "Точка MOBIS",
            "Другой",
          ])}
          {field("brand", "Марка для Excel")}
          {field("city", "Город")}
          {!linked && (
            <>
              {field("contact", "Контактное лицо")}
              {field("phone", "Телефон")}
              {field("address", "Адрес")}
            </>
          )}
          {field("method", "Условия расчёта", [
            "По счёту",
            "Аванс",
            "При получении",
          ])}
          {field("pay", "Способ оплаты", [
            "Карта",
            "Наличные",
            "Наличные через менеджера",
            "Перевод",
          ])}
        </div>
        <details>
          <summary>Взаиморасчёты, ₩</summary>
          <div className="pr-fields">
            {field("payments", "Оплачено, включая аванс")}
            {field("invoices", "Выставлено по счетам")}
            {field("refunds", "Возврат денег")}
            {field("credits", "Корректировки счетов")}
          </div>
        </details>
        <Notice error={error} />
        <div className="pr-tools">
          <Button type="submit" loading={busy}>
            Сохранить
          </Button>
          <Button variant="default" onClick={onClose}>
            Отмена
          </Button>
        </div>
      </form>
    </Modal>
  );
}
function VendorList({
  items,
  open,
  create,
  refresh,
  loading,
}: {
  items: Vendor[];
  open: (id: number) => void;
  create: () => void;
  refresh: () => void;
  loading: boolean;
}) {
  const [q, setQ] = useState("");
  const [local, setLocal] = useState(false);
  const [page, setPage] = useState(0);
  const directory = items.filter((v) => (local ? !v.onec_id : !!v.onec));
  const query = q.trim().toLowerCase();
  const digits = /^[+()\d.\s-]+$/.test(query) ? query.replace(/\D/g, "") : "";
  const found = directory.filter((v) => {
    const data = v.onec;
    const phones = data?.phones ?? [v.details.phone];
    const fields = [
      v.name,
      v.details.brand,
      v.details.city,
      v.details.kind,
      v.details.contact,
      v.details.address,
      data?.code,
      data?.first_name,
      data?.last_name,
      data?.address1,
      data?.notes,
      ...productTypes(v).flatMap((t) => [t.code, t.name]),
      ...(hasMobs(v) ? suppliedBrands(v) : []),
      ...phones,
    ];
    return (
      fields.join(" ").toLowerCase().includes(query) ||
      (digits &&
        phones.some((phone) => phone.replace(/\D/g, "").includes(digits)))
    );
  });
  const pageSize = 50;
  const last = Math.max(0, Math.ceil(found.length / pageSize) - 1);
  const current = Math.min(page, last);
  return (
    <>
      <div className="pr-tools">
        <select
          aria-label="Источник поставщиков"
          value={local ? "erp" : "onec"}
          onChange={(e) => {
            setLocal(e.target.value === "erp");
            setPage(0);
            setQ("");
          }}
        >
          <option value="onec">Поставщики из 1С</option>
          <option value="erp">Добавленные в ERP</option>
        </select>
        <input
          type="search"
          aria-label="Поиск поставщика"
          placeholder={
            local
              ? "Название, город, телефон или марка"
              : "Поставщик, тип товара, адрес, телефон или заметки"
          }
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setPage(0);
          }}
        />
        <small>
          {found.length} из {directory.length}
        </small>
        <Button
          variant="default"
          leftSection={<RefreshCw size={15} />}
          loading={loading}
          onClick={refresh}
        >
          Обновить
        </Button>
        {local && (
          <Button leftSection={<Plus size={16} />} onClick={create}>
            Новый поставщик
          </Button>
        )}
      </div>
      <div className="pr-card pr-scroll">
        <table className="pr-suppliers">
          <thead>
            <tr>
              <th>Поставщик</th>
              {(local
                ? ["Марка", "Город", "Контакт / телефон", "Оплата"]
                : [
                    "Типы товаров",
                    "First name",
                    "Last name",
                    "Address1",
                    "Телефон",
                    "Заметки",
                  ]
              ).map((title) => (
                <th key={title}>{title}</th>
              ))}
              <th>Заявок</th>
            </tr>
          </thead>
          <tbody>
            {found
              .slice(current * pageSize, (current + 1) * pageSize)
              .map((v) => (
                <tr key={v.id}>
                  <td>
                    <button className="pr-link" onClick={() => open(v.id)}>
                      {v.name}
                    </button>
                    <small>{v.onec?.code ?? v.details.kind}</small>
                  </td>
                  {v.onec ? (
                    <>
                      <td className="pr-types">
                        {typeNames(v) || (
                          <small className="pr-warning" title={typeHint(v)}>
                            {v.onec.product_types
                              ? "Не указаны"
                              : "Обновите расширение 1С"}
                          </small>
                        )}
                      </td>
                      <td>{v.onec.first_name || "—"}</td>
                      <td>{v.onec.last_name || "—"}</td>
                      <td className="pr-address">{v.onec.address1 || "—"}</td>
                      <td className="pr-phones">
                        {v.onec.phones.join("\n") || "—"}
                      </td>
                      <td className="pr-notes">{v.onec.notes || "—"}</td>
                    </>
                  ) : (
                    <>
                      <td>{v.details.brand || "—"}</td>
                      <td>{v.details.city || "—"}</td>
                      <td>
                        {v.details.contact}
                        <small>{v.details.phone || "—"}</small>
                      </td>
                      <td>
                        {v.details.method}
                        <small>{v.details.pay}</small>
                      </td>
                    </>
                  )}
                  <td>{v.requests}</td>
                </tr>
              ))}
          </tbody>
        </table>
        {!found.length && (
          <p>
            {directory.length
              ? "Нет совпадений"
              : local
                ? "В ERP пока нет местных записей."
                : "Список поставщиков из 1С пуст."}
          </p>
        )}
      </div>
      {last > 0 && (
        <div className="pr-tools">
          <Button
            size="xs"
            variant="default"
            disabled={!current}
            onClick={() => setPage(current - 1)}
          >
            Назад
          </Button>
          <span>
            {current + 1} из {last + 1}
          </span>
          <Button
            size="xs"
            variant="default"
            disabled={current >= last}
            onClick={() => setPage(current + 1)}
          >
            Далее
          </Button>
        </div>
      )}
    </>
  );
}
function VendorInfo({
  vendor: v,
  edit,
  refresh,
  loading,
}: {
  vendor: Vendor;
  edit: () => void;
  refresh: () => void;
  loading: boolean;
}) {
  const d = v.details;
  return (
    <div className="pr-card">
      <div className="pr-tools">
        <h3>{v.name}</h3>
        <Button size="xs" variant="default" onClick={edit}>
          {v.onec_id ? "Условия закупки в ERP" : "Изменить поставщика"}
        </Button>
      </div>
      {v.onec_id && (
        <VendorTypes vendor={v} refresh={refresh} loading={loading} />
      )}
      <div className="pr-stats">
        {[
          ["Тип поставщика", d.kind],
          [v.onec_id ? "Марка для Excel" : "Марка", d.brand],
          ...(v.onec_id
            ? [["Город", d.city]]
            : [
                ["Адрес", [d.city, d.address].filter(Boolean).join(", ")],
                ["Контакт", [d.contact, d.phone].filter(Boolean).join(" · ")],
              ]),
          ["Оплата", [d.method, d.pay].filter(Boolean).join(" · ")],
        ].map(([k, val]) => (
          <div key={k}>
            <small>{k}</small>
            {val || "—"}
          </div>
        ))}
      </div>
      {v.onec && (
        <>
          <h4>Данные из 1С · {v.onec.code}</h4>
          <div className="pr-stats pr-source">
            {[
              ["First name", v.onec.first_name],
              ["Last name", v.onec.last_name],
              ["Address1", v.onec.address1],
              ["Телефон", v.onec.phones.join("\n")],
              ["Заметки", v.onec.notes],
            ].map(([label, value]) => (
              <div key={label}>
                <small>{label}</small>
                {value || "—"}
              </div>
            ))}
          </div>
        </>
      )}
      <details>
        <summary>Взаиморасчёты</summary>
        <div className="pr-stats">
          {Object.entries({
            Оплачено: d.payments,
            Счета: d.invoices,
            "Получено товаров": v.received_value,
            "Возврат денег": d.refunds,
            Корректировки: d.credits,
            "Баланс в нашу пользу":
              d.payments - d.invoices - d.refunds + d.credits,
          }).map(([k, n]) => (
            <div key={k}>
              <small>{k}</small>
              {money(n)}
            </div>
          ))}
        </div>
        {v.unpriced > 0 && (
          <small>Без учёта позиций с неизвестной ценой.</small>
        )}
      </details>
    </div>
  );
}
type DeleteTarget = Pick<Doc, "id" | "version" | "stage" | "day"> & { supplier: string };

function DeleteRequestDialog({
  target,
  close,
  deleted,
}: {
  target: DeleteTarget;
  close: () => void;
  deleted: () => void;
}) {
  const { busy, run, error } = useAction();
  const remove = () =>
    void run(async () => {
      await api(root + "/requests/" + target.id + "/delete", "POST", {
        version: target.version,
        confirmed: true,
      });
      deleted();
    });
  return (
    <Modal
      opened
      centered
      title="Вы уверены?"
      onClose={() => { if (!busy) close(); }}
      closeOnEscape={!busy}
      closeOnClickOutside={!busy}
      withCloseButton={!busy}
    >
      <div className="pr pr-delete-dialog">
        <div>
          Удалить заявку <b>{idLabel(target.id)}</b> от {date(target.day)}
          {" "}поставщику <b>{target.supplier}</b>?
        </div>
        <div>
          {target.stage === "draft" && "Резервы черновика освободятся. "}
          {target.stage === "sent" && (
            <Alert color="orange" mb="sm">
              Заявка уже отправлена. ERP перестанет учитывать заказанные
              количества, ответы и приёмку по ней. Позиции могут снова попасть
              в закупку. Заказ у поставщика не отменится.
            </Alert>
          )}
          Заказы покупателей в 1С останутся без изменений.
        </div>
        <Notice error={error} />
        <div className="pr-tools">
          <Button type="button" variant="default" data-autofocus disabled={busy} onClick={close}>
            Отмена
          </Button>
          <Button type="button" color="red" loading={busy} onClick={remove}>
            Удалить
          </Button>
        </div>
      </div>
    </Modal>
  );
}

function RequestList({
  vendor,
  open,
  create,
  remove,
}: {
  remove?: (target: DeleteTarget) => void;
  vendor?: Vendor;
  open: (id: number) => void;
  create: () => void;
}) {
  const [input, setInput] = useState(""),
    [q, setQ] = useState(""),
    [page, setPage] = useState(1);
  const [filter, setFilter] = useState("");
  const params = new URLSearchParams({
    q,
    page: String(page),
    supplier_id: String(vendor?.id || 0),
    stage: filter,
  });
  const list = useQuery({
    queryKey: ["supply", "requests", params.toString()],
    queryFn: () => api<RecordRow[]>(root + "/requests?" + params),
    retry: false,
  });
  const items = list.data || [];
  return (
    <>
      <div className="pr-tools">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setPage(1);
            setQ(input.trim().replace(/^ЗП-0*/i, ""));
          }}
          className="pr-tools"
        >
          <input
            type="search"
            value={input}
            placeholder="Заявка, заказ, поставщик, артикул"
            onChange={(e) => {
              setInput(e.target.value);
              if (!e.target.value) {
                setQ("");
                setPage(1);
              }
            }}
          />
          <Button type="submit" variant="default" aria-label="Поиск">
            <Search size={16} />
          </Button>
        </form>
        <select
          aria-label="Статус"
          value={filter}
          onChange={(e) => {
            setFilter(e.target.value);
            setPage(1);
          }}
        >
          <option value="">Все заявки</option>
          <option value="draft">Черновики</option>
          <option value="sent">Отправленные</option>
          <option value="cancelled">Отменённые</option>
        </select>
        <Button
          variant="default"
          aria-label="Обновить список"
          onClick={() => void list.refetch()}
        >
          <RefreshCw size={15} />
        </Button>
        <Button onClick={create} leftSection={<Plus size={16} />}>
          Новая заявка
        </Button>
      </div>
      <Notice error={list.error} />
      {list.isPending ? (
        <Loader size="sm" />
      ) : (
        <div className="pr-card pr-scroll">
          <table>
            <thead>
              <tr>
                <th>Заявка / дата</th>
                <th>Поставщик</th>
                <th>Статус</th>
                <th>План поставки</th>
                <th>Заказов</th>
                <th>Получено / всего</th>
                <th>Сумма</th>
                <th>Ответственный</th>
                {remove && <th aria-label="Действия" />}
              </tr>
            </thead>
            <tbody>
              {items.map((r) => (
                <tr key={r.id}>
                  <td>
                    <button className="pr-link" onClick={() => open(r.id)}>
                      {idLabel(r.id)}
                    </button>
                    <small>{date(r.day)}</small>
                  </td>
                  <td>
                    {r.supplier}
                    <small>{r.header.brand}</small>
                  </td>
                  <td>
                    <Badge stage={r.stage} values={r} />
                  </td>
                  <td>{date(r.due)}</td>
                  <td>{r.orders}</td>
                  <td>
                    {r.received} / {r.asked}
                  </td>
                  <td>{r.unpriced ? "—" : money(r.amount)}</td>
                  <td>{r.owner}</td>
                  {remove && (
                    <td>
                      <Button
                        type="button"
                        color="red"
                        variant="subtle"
                        size="compact-sm"
                        title="Удалить заявку"
                        aria-label={"Удалить заявку " + idLabel(r.id)}
                        onClick={() => remove(r)}
                      >
                        <Trash2 size={16} />
                      </Button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
          {!items.length && (
            <p>
              Заявок пока нет. Создайте заявку и подберите позиции из заказов
              1С.
            </p>
          )}
        </div>
      )}
      {(page > 1 || items[0]?.total > 50) && (
        <div className="pr-tools">
          <Button
            size="xs"
            variant="default"
            disabled={page === 1}
            onClick={() => setPage(page - 1)}
          >
            Назад
          </Button>
          {page}
          <Button
            size="xs"
            variant="default"
            disabled={!items.length || page * 50 >= items[0].total}
            onClick={() => setPage(page + 1)}
          >
            Далее
          </Button>
        </div>
      )}
    </>
  );
}
const pickerPageSize = 16;
const channelKey = (id: string) => ["supply-invoice-channel", id] as const;
const invoiceAmount = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 4,
});

function InvoiceCard({
  order,
  opened,
  onOpen,
}: {
  order: Invoice;
  opened: boolean;
  onOpen: () => void;
}) {
  const { number, client, channel, project, status, procurement } = order;
  const day = date(order.date.slice(0, 10));
  const salesChannel = project.trim();
  const orderStatus = status.trim() || "Без статуса";
  const channelNumber = channel.trim();
  const amount = [
    invoiceAmount.format(Number(order.amount)),
    order.currency_name || order.currency,
  ]
    .filter(Boolean)
    .join(" ");
  const retry = procurement?.status === "Нужна дозакупка";
  const ordered = procurement
    ? `Заказано ${procurement.sent + procurement.received} из ${procurement.total}`
    : "Заказано —";
  const drafts = procurement?.reserved ?? "—";
  const details = [
    [number, channelNumber && `(${channelNumber})`, day].filter(Boolean).join(" "),
    `${client || "—"} (${salesChannel || "Канал не указан"})`,
    `${orderStatus} · ${amount}`,
    `${ordered} · В черновиках ${drafts}`,
    procurement && "Закупка · " + procurement.status,
    procurement && "К закупке " + procurement.free + " шт.",
  ].filter(Boolean);
  return (
    <Tooltip
      label={<span style={{ whiteSpace: "pre-line" }}>{details.join("\n")}</span>}
      openDelay={250}
      events={{ hover: true, focus: true, touch: false }}
      multiline
      maw={320}
      withArrow
    >
      <button
        type="button"
        aria-label={details.join(", ")}
        aria-expanded={opened}
        className={opened ? "selected" : ""}
        data-reorder={retry || undefined}
        onClick={onOpen}
      >
        <span className="pr-invoice-row pr-invoice-meta">
          <b>
            <bdi dir="ltr">{number}</bdi>
          </b>
          {channelNumber && (
            <span className="pr-invoice-channel">
              (<span>{channelNumber}</span>)
            </span>
          )}
          <time dateTime={order.date.slice(0, 10)}>{day.slice(0, 5)}</time>
        </span>
        <span className="pr-invoice-row">
          <span className="pr-invoice-client">{client || "—"}</span>
          {salesChannel && (
            <span className="pr-invoice-project">
              (<span>{salesChannel}</span>)
            </span>
          )}
        </span>
        <span className="pr-invoice-row">
          <span className="pr-invoice-status">{orderStatus}</span>
          <span className="pr-invoice-amount">{amount}</span>
        </span>
        <span
          className="pr-invoice-row pr-invoice-ordered"
          data-large={procurement && procurement.total >= 100 ? true : undefined}
        >
          <span>{ordered}</span>
          <span className="pr-invoice-drafts">
            <span>В черновиках</span>
            <span>Черн.</span>{" "}
            {drafts}
          </span>
        </span>
      </button>
    </Tooltip>
  );
}

function blockingReason(line: Available, supplier: number) {
  return (
    line.blocked ||
    (line.declined.includes(supplier)
      ? "Этот поставщик отказал"
      : !line.free
        ? "Нет свободного остатка"
        : "")
  );
}

function Picker({
  doc,
  supplier,
  mobs,
  enabled,
  chosen,
  setChosen,
}: {
  doc?: Doc;
  supplier: number;
  mobs: string;
  enabled: boolean;
  chosen: SelectionMap;
  setChosen: (v: SelectionMap) => void;
}) {
  const cache = useQueryClient();
  const [input, setInput] = useState(""),
    [search, setSearch] = useState(""),
    [paging, setPaging] = useState({ supplier, mobs, page: 1 });
  const changed = paging.supplier !== supplier || paging.mobs !== mobs;
  const page = changed ? 1 : paging.page;
  const setPage = (page: number) => setPaging({ supplier, mobs, page });
  if (changed) setPage(1);
  const [orderStatus, setOrderStatus] = useState("default");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const invalidRange = !!(dateFrom && dateTo && dateFrom > dateTo);
  const [opened, setOpened] = useState<string[]>(() =>
    Array.from(new Set(doc?.lines.map((l) => l.invoice))),
  );
  const [q, setQ] = useState(""),
    [mode, setMode] = useState("all");
  const params = new URLSearchParams({
    supplier_id: String(supplier),
    exclude: String(doc?.id || 0),
    status: orderStatus || "all",
    q: search,
    page: String(page),
    page_size: String(pickerPageSize),
  });
  if (dateFrom) params.set("date_from", dateFrom);
  if (dateTo) params.set("date_to", dateTo);
  const list = useQuery({
    queryKey: ["supply", "orders", params.toString(), mobs],
    enabled: enabled && !invalidRange,
    queryFn: () =>
      api<{ orders: Invoice[]; total: number }>(root + "/orders?" + params),
    gcTime: 0,
    retry: false,
  });
  const exclude = doc?.id || 0;
  const details = useQueries({
    queries: (enabled ? opened : []).map((id) => ({
      queryKey: ["supply", "pick", id, exclude, supplier, mobs],
      queryFn: () =>
        api<Order>(
          root + "/orders/" + id + "?exclude=" + exclude + "&supplier_id=" + supplier,
        ),
      retry: false,
      gcTime: 0,
      refetchOnWindowFocus: false,
    })),
  });
  if (!enabled) return null;
  // Wait for every open order so the batch never silently skips a failed or pending request.
  const ready = details.every((result) => result.isSuccess && !result.isFetching);
  const available = ready
    ? details.flatMap(({ data }) =>
        data?.lines.filter((line) => !blockingReason(line, supplier)) ?? [],
      )
    : [];
  const selectAll = () => {
    if (!available.length) return;
    const next: SelectionMap = new Map();
    for (const line of available) {
      next.set(rowKey(line), { ...line, asked: line.free });
    }
    setChosen(next);
    setQ("");
    setMode("all");
  };
  const show = (id: string) =>
    setOpened([id, ...opened.filter((v) => v !== id)]);
  const close = (id: string) => {
    setOpened(opened.filter((v) => v !== id));
    const copy = new Map(chosen);
    chosen.forEach((v, k) => {
      if (v.invoice === id) copy.delete(k);
    });
    setChosen(copy);
  };
  const orders = list.data?.orders || [];
  return (
    <>
      <div className="pr-card pr-picker">
        <h3>Подбор из заказов покупателей</h3>
        <div className="pr-tools pr-pick-filters">
          <select
            aria-label="Статус заказа в подборе"
            value={orderStatus}
            onChange={(e) => {
              setOrderStatus(e.target.value);
              setPage(1);
            }}
          >
            <option value="default">Готов к закупке + дозакупка</option>
            <option value="Готов к закупке">Готов к закупке</option>
            <option value="reorder">Нужна дозакупка</option>
            <option value="accepted_reorder">Заказ принят + дозакупка</option>
            <option value="Заказ принят">Заказ принят</option>
            <option value="Ждем товары">Ждём товары</option>
            <option value="Частично получен">Частично получен</option>
            <option value="">Все статусы</option>
          </select>
          <input
            aria-label="Заказ или клиент"
            type="search"
            maxLength={100}
            value={input}
            placeholder="Заказ или клиент"
            onChange={(e) => {
              setInput(e.target.value);
              if (!e.target.value) {
                setSearch("");
                setPage(1);
              }
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                setSearch(input);
                setPage(1);
              }
            }}
          />
          <Button
            size="sm"
            variant="default"
            leftSection={<Search size={15} />}
            onClick={() => {
              setSearch(input);
              setPage(1);
            }}
          >
            Найти в 1С
          </Button>
          <div className="pr-pick-range">
            <div
              className="pr-period"
              onKeyDown={(e) => {
                if (e.key === "Enter" && e.target instanceof HTMLInputElement)
                  e.preventDefault();
              }}
            >
              <label>
                С
                <input
                  type="date"
                  aria-label="Дата заказа с"
                  aria-invalid={invalidRange}
                  value={dateFrom}
                  onChange={(e) => {
                    setDateFrom(e.target.value);
                    setPage(1);
                  }}
                />
              </label>
              <label>
                По
                <input
                  type="date"
                  aria-label="Дата заказа по"
                  aria-invalid={invalidRange}
                  value={dateTo}
                  onChange={(e) => {
                    setDateTo(e.target.value);
                    setPage(1);
                  }}
                />
              </label>
              <button
                type="button"
                disabled={!dateFrom && !dateTo}
                aria-label="Сбросить период"
                title="Сбросить период"
                onClick={() => {
                  setDateFrom("");
                  setDateTo("");
                  setPage(1);
                }}
              >
                <X size={16} />
              </button>
            </div>
            <div className="pr-pick-pages">
              <Button
                variant="subtle"
                disabled={page <= 1}
                onClick={() => setPage(page - 1)}
              >
                Назад
              </Button>
              <small>
                {page} / {Math.max(1, Math.ceil((list.data?.total || 0) / pickerPageSize))}
              </small>
              <Button
                variant="subtle"
                disabled={!list.data || page * pickerPageSize >= list.data.total}
                onClick={() => setPage(page + 1)}
              >
                Далее
              </Button>
            </div>
          </div>
        </div>
        <Notice error={list.error} />
        {invalidRange ? (
          <p role="alert" className="pr-warning">
            Дата начала позже даты окончания.
          </p>
        ) : list.isPending ? (
          <Loader size="sm" />
        ) : (
          <div className="pr-invoices">
            {orders.map((o) => (
              <InvoiceCard
                key={o.id}
                order={o}
                opened={opened.includes(o.id)}
                onOpen={() => {
                  cache.setQueryData(channelKey(o.id), o.channel.trim());
                  setMode("all");
                  setQ("");
                  show(o.id);
                }}
              />
            ))}
          </div>
        )}
        {!orders.length && !list.isPending && !list.error && (
          <p>Для выбранного поставщика нет заказов с доступными позициями.</p>
        )}
      </div>
      {!!opened.length && (
        <div className="pr-tools">
          <input
            type="search"
            placeholder="Артикул или название в открытых заказах"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          {[
            ["all", "Все позиции"],
            ["free", "К закупке"],
            ["chosen", "Выбрано · " + chosen.size],
          ].map(([k, label]) => (
            <Button
              size="xs"
              key={k}
              variant={mode === k ? "filled" : "default"}
              onClick={() => {
                setMode(k);
                setQ("");
              }}
            >
              {label}
            </Button>
          ))}
          <Button
            type="button"
            size="xs"
            variant="light"
            title="Выбрать весь свободный остаток во всех открытых заказах"
            disabled={!available.length}
            onClick={selectAll}
          >
            Выбрать все
          </Button>
          <Button
            size="xs"
            variant="subtle"
            onClick={() => setChosen(new Map())}
          >
            Очистить подбор
          </Button>
        </div>
      )}
      {opened.map((id, index) => (
        <PickOrder
          key={id}
          id={id}
          data={details[index].data}
          error={details[index].error}
          {...{ supplier, mobs, chosen, setChosen, q, mode }}
          close={() => close(id)}
        />
      ))}
    </>
  );
}
function PickOrder({
  id,
  data,
  error,
  supplier,
  mobs,
  chosen,
  setChosen,
  q,
  mode,
  close,
}: {
  id: string;
  data?: Order;
  error: Error | null;
  supplier: number;
  mobs: string;
  chosen: SelectionMap;
  setChosen: (v: SelectionMap) => void;
  q: string;
  mode: string;
  close: () => void;
}) {
  const selected = [...chosen.values()].filter((l) => l.invoice === id);
  const block = (line: Available) => blockingReason(line, supplier);
  const filtered =
    (!error &&
      data?.lines.filter(
        (l) =>
          (!q ||
            [l.name, l.part, l.kind, data.number, data.client]
              .join(" ")
              .toLowerCase()
              .includes(q.trim().toLowerCase())) &&
          (mode === "all" ||
            (mode === "chosen" ? chosen.has(rowKey(l)) : !block(l))),
      )) ||
    [];
  const pick = (line: Available, asked: number) => {
    const copy = new Map(chosen);
    if (asked) copy.set(rowKey(line), { ...line, asked });
    else copy.delete(rowKey(line));
    setChosen(copy);
  };
  const missing = data
    ? selected.filter((s) => !data.lines.some((l) => rowKey(s) === rowKey(l)))
    : [];
  if (data && !error && !selected.length && !data.lines.some((l) => !block(l)))
    return null;
  if (data && !filtered.length && !missing.length && (mode !== "all" || q))
    return null;
  return (
    <section className="pr-card">
      <div className="pr-tools">
        <h3>
          {data ? data.number + " · " + data.client : "Заказ 1С"}
          <small>{data?.status}</small>
          <PurchaseStatus data={data?.procurement} />
        </h3>
        <Button
          size="xs"
          variant="subtle"
          color="gray"
          onClick={() => {
            if (
              !selected.length ||
              confirm("Убрать заказ и выбранные позиции из подбора?")
            )
              close();
          }}
        >
          Убрать заказ
        </Button>
      </div>
      <Notice error={error} />
      {!data && !error && <Loader size="sm" />}
      {data && !error && !data.lines.length && (
        <p>В этом заказе нет товаров, подходящих выбранному поставщику.</p>
      )}
      {!error && !!data?.lines.length && data.excluded_count > 0 && (
        <small>
          Скрыто позиций по типу товара{mobs && " или марке автомобиля"} ·{" "}
          {data.excluded_count}
        </small>
      )}
      {missing.map((l) => (
        <div className="pr-warning" key={rowKey(l)}>
          {l.part} · {l.kind} — позиция изменилась в 1С или не подходит
          поставщику.{" "}
          <button
            type="button"
            className="pr-link"
            onClick={() => {
              const copy = new Map(chosen);
              copy.delete(rowKey(l));
              setChosen(copy);
            }}
          >
            Убрать
          </button>
        </div>
      ))}
      {!!filtered.length && (
        <div className="pr-scroll">
          <table className="pr-pick-items">
            <thead>
              <tr>
                <th scope="col">Деталь</th>
                <th scope="col">В заказе</th>
                <th scope="col">В заявку</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((l) => {
                const key = rowKey(l),
                  n = chosen.get(key)?.asked || 0,
                  reason = block(l),
                  max = reason ? 0 : l.free;
                return (
                  <tr key={key} className={n ? "pr-selected" : ""}>
                    <td>
                      <label className="pr-part">
                        <input
                          type="checkbox"
                          checked={!!n}
                          disabled={!!reason && !n}
                          onChange={() => pick(l, n ? 0 : max)}
                        />
                        <span>
                          <b>{l.part}</b> {l.kind}
                          {!!l.mobs_brands?.length && (
                            <span className="pr-part-brands">
                              {l.mobs_brands.join(" / ")}
                            </span>
                          )}
                          <small>{l.name}</small>
                        </span>
                      </label>
                      {(reason || l.declined.length > 0) && (
                        <small className="pr-warning">
                          {reason ||
                            (l.declined.length > 1
                              ? "Ручной поиск"
                              : "Повторная закупка")}
                        </small>
                      )}
                      {!!l.history.length && (
                        <details>
                          <summary>Заявки ({l.history.length})</summary>
                          {l.history.map((h) => (
                            <small key={h.id}>
                              {idLabel(h.id)} · {h.supplier} ·{" "}
                              {h.stage === "draft"
                                ? "Резерв " + h.asked
                                : "Запрошено " +
                                  h.asked +
                                  " · обещано " +
                                  h.promised +
                                  " · получено " +
                                  h.received +
                                  " · отказ " +
                                  h.refused}
                            </small>
                          ))}
                        </details>
                      )}
                    </td>
                    <td>{l.qty}</td>
                    <td>
                      <input
                        aria-label={"В заявку " + l.part}
                        type="number"
                        min={0}
                        step={1}
                        max={max}
                        disabled={!!reason && !n}
                        value={n || ""}
                        placeholder="0"
                        onChange={(e) => pick(l, Number(e.target.value))}
                      />
                      {n > 0 && (
                        <small className={n > max ? "pr-warning" : ""}>
                          {n > max ? "Проверить" : "Остаток " + (max - n)}
                        </small>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
function Editor({
  doc,
  vendor,
  dir,
  user,
  done,
  cancel,
  reload,
  loading,
}: {
  doc?: Doc;
  vendor?: Vendor;
  dir: Directory;
  user: User;
  done: (id: number) => void;
  cancel: () => void;
  reload: () => void;
  loading: boolean;
}) {
  const [sid, setSid] = useState(
    doc?.supplier_id ||
      vendor?.id ||
      dir.items.find(selectable)?.id ||
      dir.items.find((v) => v.onec)?.id ||
      0,
  );
  const supplier = dir.items.find((v) => v.id === sid);
  const hint = typeHint(supplier);
  const [chosen, setChosen] = useState<SelectionMap>(
    () => new Map(doc?.lines.map((l) => [rowKey(l), l])),
  );
  const [brand, setBrand] = useState(
    doc?.header.brand || supplier?.details.brand || "",
  );
  const [name, setName] = useState(
    doc?.header.vendor || supplier?.name.slice(0, 120) || "",
  );
  const { error, busy, run } = useAction();
  const selected = Array.from(chosen.values());
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (hint || !chosen.size || loading) return;
    const f = Object.fromEntries(new FormData(e.currentTarget));
    void run(async () => {
      const saved = await api<{ id: number }>(
        root + "/requests" + (doc ? "?key=" + doc.id : ""),
        "POST",
        {
          version: doc?.version || 0,
          supplier_id: sid,
          day: f.day,
          owner: f.owner,
          due: f.due,
          header: { buyer: f.buyer, phone: f.phone, brand, vendor: name },
          lines: selected.map(({ invoice, part, kind, asked }) => ({
            invoice,
            part,
            kind,
            asked,
          })),
        },
      );
      done(saved.id);
    });
  };
  return (
    <form className="pr" onSubmit={submit}>
      <div className="pr-tools">
        <Button
          variant="default"
          leftSection={<ArrowLeft size={16} />}
          onClick={cancel}
        >
          Назад
        </Button>
        <h3>
          {doc
            ? idLabel(doc.id) + " · Подбор заказов"
            : "Новая заявка на поставку"}
        </h3>
      </div>
      <div className="pr-card">
        <div className="pr-fields pr-four">
          <Field label="Поставщик">
            <select
              required
              value={sid}
              onChange={(e) => {
                const value = Number(e.target.value);
                if (
                  chosen.size &&
                  !confirm(
                    "Сменить поставщика и очистить выбранные позиции? Открытые заказы будут проверены заново.",
                  )
                )
                  return;
                setChosen(new Map());
                setSid(value);
                const s = dir.items.find((v) => v.id === value);
                setBrand(s?.details.brand || "");
                setName(s?.name.slice(0, 120) || "");
              }}
            >
              {!sid && <option value={0}>Выберите поставщика из 1С</option>}
              {dir.items
                .filter((v) => !!v.onec || v.id === sid)
                .map((v) => (
                  <option value={v.id} key={v.id}>
                    {v.name}
                    {v.onec?.code
                      ? " · " + v.onec.code
                      : v.onec_id
                        ? " · нет в списке 1С"
                        : " · ERP"}
                    {v.onec && !productTypes(v).length && " · нет типов"}
                    {hasMobs(v) && " · " + mobsLabel(v)}
                  </option>
                ))}
            </select>
          </Field>
          <Field label="Дата заявки">
            <input
              type="date"
              name="day"
              required
              defaultValue={doc?.day || day()}
            />
          </Field>
          <Field label="План поставки">
            <input
              type="date"
              name="due"
              required
              defaultValue={doc?.due || day(2)}
            />
          </Field>
          <Field label="Ответственный">
            <input
              name="owner"
              defaultValue={doc?.owner || user.display_name}
              required
              maxLength={120}
            />
          </Field>
        </div>
        <div className="pr-tools pr-type-info">
          <span role="status" className={hint ? "pr-warning" : ""}>
            {hint || (supplier && "Типы товаров · " + typeNames(supplier))}
          </span>
          <Button
            size="xs"
            variant="subtle"
            loading={loading}
            onClick={reload}
            leftSection={<RefreshCw size={14} />}
          >
            Обновить из 1С
          </Button>
        </div>
        <h4>Шапка Excel</h4>
        <div className="pr-fields pr-four">
          <Field label="Заказчик · 주문">
            <input
              name="buyer"
              defaultValue={doc?.header.buyer || dir.defaults.buyer}
              required
              maxLength={120}
            />
          </Field>
          <Field label="Телефон · H.P.">
            <input
              name="phone"
              defaultValue={doc?.header.phone || dir.defaults.phone}
              required
              maxLength={120}
            />
          </Field>
          <Field label="Марка">
            <input
              value={brand}
              onChange={(e) => setBrand(e.target.value)}
              required
              maxLength={120}
            />
          </Field>
          <Field label="Поставщик в Excel">
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              maxLength={120}
            />
          </Field>
        </div>
      </div>
      <Picker
        {...{ doc, chosen, setChosen }}
        supplier={sid}
        mobs={supplier && hasMobs(supplier) ? mobsLabel(supplier) : ""}
        enabled={!hint}
      />
      <div className="pr-foot">
        <Notice error={error} />
        <div className="pr-tools">
          <b>
            {new Set(selected.map((r) => r.invoice)).size} зак. ·{" "}
            {new Set(selected.map(groupKey)).size} поз. ·{" "}
            {sum(selected, (r) => r.asked)} шт.
          </b>
          <span>{amount(selected)}</span>
          <Button
            type="submit"
            disabled={!chosen.size || !!hint || loading}
            loading={busy}
          >
            {doc ? "Сохранить подбор" : "Сохранить черновик"}
          </Button>
        </div>
      </div>
    </form>
  );
}
function useInvoiceChannels(lines: Line[]) {
  const cache = useQueryClient();
  const [channels, setChannels] = useState<Record<string, string>>({});
  // Only restart the lookup when the invoice UUIDs change, not on every reply.
  const invoiceIds = [...new Set(lines.map((line) => line.invoice))].join(",");
  useEffect(() => {
    if (!invoiceIds) return;
    let active = true;
    // Saved lines only carry the 1C invoice ID and number. Two workers share
    // the queue so a large request does not open every invoice at once.
    const pending = invoiceIds.split(",").values();
    const load = async () => {
      while (active) {
        const next = pending.next();
        if (next.done) return;
        const id = next.value;
        try {
          const channel = await cache.fetchQuery({
            queryKey: channelKey(id),
            queryFn: async () => {
              const order = await api<Pick<Invoice, "id" | "channel">>(
                "/api/onec-orders/" + encodeURIComponent(id),
              );
              return order.id === id ? order.channel.trim() : "";
            },
            staleTime: 5 * 60_000,
            retry: false,
          });
          if (active) setChannels((prev) => ({ ...prev, [id]: channel }));
        } catch {
          // Keep the 1C number usable if this invoice is unavailable.
        }
      }
    };
    for (let worker = 0; worker < 2; worker++) void load();
    return () => {
      active = false;
    };
  }, [cache, invoiceIds]);
  return channels;
}

function AnswerFields({ line, channel }: { line: Line; channel?: string }) {
  const [promised, setPromised] = useState(String(line.promised));
  const [refused, setRefused] = useState(String(line.refused));
  const [received, setReceived] = useState(String(line.received));
  const max = line.asked - line.refused;
  const remaining = line.asked - Number(promised) - Number(refused);
  const canOffer = (value: string) =>
    value !== "" && Number.isInteger(+value) && +value >= line.received && +value <= max;
  const offer = (value: string) => {
    setPromised(value);
    if (canOffer(value)) setRefused(String(line.asked - Number(value)));
  };
  const valid = canOffer(promised) && refused !== "" && received !== "" &&
    Number.isInteger(+refused) && +refused >= line.refused && remaining >= 0 &&
    Number.isInteger(+received) && +received >= line.received && +received <= +promised;
  return (
    <>
      <div>
        <b>{line.part} · {line.kind}</b>
        <small>Заказ {line.number}{channel && ` (${channel})`} · Запрошено {line.asked} шт.</small>
      </div>
      <div className="pr-tools">
        <Button type="button" variant="default" size="xs" onClick={() => offer(String(max))}>
          {line.refused ? "Поставит весь остаток" : "Поставит всё"}
        </Button>
        <Button type="button" variant="light" color="red" size="xs"
          disabled={line.received === max}
          onClick={() => offer(String(line.received))}>
          {line.received ? "Отказ от остатка" : "Полный отказ"}
        </Button>
      </div>
      <div className="pr-fields">
        <Field label="Поставит всего, шт.">
          <input name="promised" type="number" step={1} required autoFocus
            min={line.received} max={max} value={promised}
            onFocus={(e) => e.currentTarget.select()}
            onChange={(e) => offer(e.target.value)} />
        </Field>
        <Field label="Отказано, шт.">
          <input name="refused" type="number" step={1} required
            min={line.refused} max={line.asked - Number(promised)}
            value={refused} onChange={(e) => setRefused(e.target.value)} />
        </Field>
      </div>
      <small>
        Введите, сколько поставщик поставит с учётом уже полученного.
        Остаток попадёт в отказ. Если по части товара ответа ещё нет, уменьшите отказ.
      </small>
      <Field label="Фактически получено всего, шт.">
        <input name="received" type="number" step={1} required
          min={line.received} max={Number(promised)}
          value={received} onChange={(e) => setReceived(e.target.value)} />
      </Field>
      <div className="pr-answer-summary" aria-live="polite">
        {valid ? (
          <>
            <b>Поставит {promised} из {line.asked} шт.</b>
            {remaining > 0 && <div>Ждём ответа по {remaining} шт.</div>}
            {+refused > line.refused && (
              <div className="pr-warning">
                Для дозакупки у другого поставщика освободится {+refused - line.refused} шт.
              </div>
            )}
          </>
        ) : (
          <div className="pr-warning" role="alert">
            Проверьте количества. Поставщик может подтвердить от {line.received} до {max} шт.
            Получено не может быть больше, чем он поставит.
          </div>
        )}
        <small>После сохранения уменьшить отказ и приёмку нельзя.</small>
      </div>
      <Button type="submit" disabled={!valid}>Сохранить</Button>
    </>
  );
}

type PromiseDraft = { version: number; values: Map<number, string> };

function previewPromise(line: Line, value: string) {
  const promised = Number(value);
  if (!/^\d+$/.test(value) || promised < line.received || promised > line.asked - line.refused)
    return null;
  return { ...line, promised, refused: line.asked - promised };
}

function DocumentView({
  doc,
  supplier,
  edit,
  back,
  refresh,
  remove,
}: {
  remove?: (target: DeleteTarget) => void;
  doc: Doc;
  supplier: Vendor;
  edit: () => void;
  back: () => void;
  refresh: () => Promise<void>;
}) {
  const [answer, setAnswer] = useState<(Line & { version: number })>();
  const [changes, setChanges] = useState<PromiseDraft>();
  const [saveError, setSaveError] = useState<unknown>();
  const cache = useQueryClient();
  const channels = useInvoiceChannels(doc.lines);
  const { error, busy, run } = useAction();
  const path = root + "/requests/" + doc.id;
  const draft = doc.stage === "draft",
    sent = doc.stage === "sent";
  const updates = doc.status_updates ?? [];
  const retryable = updates.some((u) => ["pending", "failed"].includes(u.state));
  const stale = changes && (changes.version !== doc.version ||
    (saveError instanceof ApiError && saveError.status === 409));
  const previews = new Map<number, Line | null>();
  const groups = new Map<string, Line[]>();
  for (const line of doc.lines) {
    const value = changes?.values.get(line.id);
    if (value !== undefined) previews.set(line.id, previewPromise(line, value));
    const k = groupKey(line);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k)!.push(line);
  }
  const pending = Array.from(previews.values()).filter((l): l is Line => l !== null);
  const invalid = pending.length !== previews.size;
  const extraRefused = sum(doc.lines, (l) => (previews.get(l.id)?.refused ?? l.refused) - l.refused);
  useEffect(() => {
    if (!changes) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [changes]);

  const changePromise = (line: Line, value?: string) => {
    if (busy || stale) return;
    const values = new Map(changes?.values);
    const proposed = value === undefined ? null : previewPromise(line, value);
    if (value === undefined || (proposed?.promised === line.promised && proposed.refused === line.refused))
      values.delete(line.id);
    else values.set(line.id, value);
    setChanges(values.size ? { version: changes?.version ?? doc.version, values } : undefined);
    setSaveError(undefined);
  };
  const savePromises = () => {
    if (!sent || !changes || stale || invalid || !pending.length) return;
    void run(async () => {
      setSaveError(undefined);
      try {
        await api(path + "/promises", "POST", {
          version: changes.version,
          lines: pending.map(({ id, promised, refused }) => ({ id, promised, refused })),
        });
      } catch (e) {
        setSaveError(e);
        return;
      }
      // Keep the accepted quantities visible even if the subsequent read fails.
      cache.setQueryData<Doc>(["supply", "doc", doc.id], (current) =>
        current?.version === changes.version ? {
          ...current, version: current.version + 1,
          lines: current.lines.map((l) => previews.get(l.id) ?? l),
        } : current,
      );
      setChanges(undefined);
      await refresh();
    });
  };
  const quantity = (line: Line, group = false) => {
    const max = line.asked - line.refused;
    if (!sent || max === line.received) return line.promised;
    const value = changes?.values.get(line.id);
    const bad = previews.get(line.id) === null;
    const label = `Обещано всего · ${line.part} · ${line.kind}`;
    return (
      <>
        <input
          type="number" inputMode="numeric" min={line.received} max={max} step={1}
          className="pr-promise" aria-invalid={bad} data-line={line.id} data-edited={value !== undefined}
          aria-label={group ? label : `${label} · заказ ${line.number}`}
          title={`От ${line.received} до ${max} шт. Остаток попадёт в отказ.`}
          value={value ?? line.promised}
          disabled={busy || stale}
          tabIndex={group ? -1 : 0}
          onFocus={(e) => e.currentTarget.select()}
          // Typing 0 over a pending 0 is an explicit refusal, focusing alone isn't.
          onInput={(e) => changePromise(line, e.currentTarget.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") changePromise(line);
            if (e.key !== "Enter") return;
            e.preventDefault();
            if (bad) return;
            const fields = e.currentTarget.closest("table")!.querySelectorAll<HTMLInputElement>(
              "tr:not(.pr-group) input.pr-promise:enabled",
            );
            const index = Array.from(fields).findIndex((input) => input.dataset.line === String(line.id));
            if (fields[index + 1]) fields[index + 1].focus();
            else e.currentTarget.blur();
          }}
        />
        {bad && !group && <small className="pr-warning">Целое от {line.received} до {max}</small>}
      </>
    );
  };
  const state = totals(doc.lines);
  const post = (suffix: string, fields = {}) =>
    void run(async () => {
      await api(path + "/" + suffix, "POST", {
        ...fields,
        version: answer?.version ?? doc.version,
      });
      setAnswer(undefined);
      await refresh();
    });
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.currentTarget));
    if (answer)
      post("lines/" + answer.id, {
        promised: Number(f.promised),
        received: Number(f.received),
        refused: Number(f.refused),
      });
  };
  return (
    <>
      <div className="pr-tools">
        <Button
          size="sm"
          variant="default"
          leftSection={<ArrowLeft size={16} />}
          disabled={busy}
          onClick={() => {
            if (!changes || confirm("Выйти без сохранения ответа поставщика?")) back();
          }}
        >
          К списку
        </Button>
        <h3>
          {idLabel(doc.id)} от {date(doc.day)}
        </h3>
        <Badge stage={doc.stage} values={state} />
        {draft && (
          <Button variant="default" onClick={edit} disabled={busy}>
            Подобрать заказы
          </Button>
        )}
        {(draft || sent) && (
          <Button
            color="teal"
            disabled={busy}
            leftSection={<FileSpreadsheet size={16} />}
            onClick={() =>
              void run(() =>
                downloadFile(path + "/excel", "ORDER-" + doc.id + ".xlsx"),
              )
            }
          >
            Сформировать Excel
          </Button>
        )}
        {remove && (
          <Button
            type="button"
            color="red"
            variant="subtle"
            disabled={busy || !!changes}
            leftSection={<Trash2 size={16} />}
            onClick={() => remove({ ...doc, supplier: supplier?.name || doc.header.vendor })}
          >
            Удалить заявку
          </Button>
        )}
      </div>
      <Notice error={error} />
      {sent && updates.length > 0 && (
        <Alert color={updates.some((u) => u.state === "failed") ? "orange" : "blue"}
          title="Статусы заказов покупателей в 1С">
          {updates.map((u, i) => (
            <div key={i}>
              {u.number} · {u.state === "synced" ? "Переход в «Ждём товары» подтверждён"
                : u.state === "pending" ? "Ожидаем подтверждения 1С" : u.error}
            </div>
          ))}
          {retryable && (
            <Button mt="xs" size="xs" variant="default" loading={busy} disabled={!!changes} onClick={() => post("sync")}>
              Повторить синхронизацию с 1С
            </Button>
          )}
        </Alert>
      )}
      <section className="pr-card">
        <div className="pr-stats">
          {Object.entries({
            Поставщик: supplier?.name,
            Ответственный: doc.owner,
            "План поставки": date(doc.due),
            Запрошено: state.asked + " шт.",
            Сумма: amount(doc.lines),
          }).map(([k, v]) => (
            <div key={k}>
              <small>{k}</small>
              <b>{v}</b>
            </div>
          ))}
        </div>
        <details>
          <summary>Шапка Excel</summary>
          <p>
            {doc.header.buyer} · {doc.header.phone} · {date(doc.day)} ·{" "}
            {doc.header.brand} · {doc.header.vendor}
          </p>
        </details>
      </section>
      <div className="pr-card pr-scroll">
        <h3>Товары и распределение по заказам</h3>
        {sent && (
          <small className="pr-promise-hint">
            Введите обещанное количество. Остаток попадёт в «Отказано» только в изменённых строках.
            Если ответа по части товара ещё нет, используйте «Ответ / приёмка».
          </small>
        )}
        <table>
          <thead>
            <tr>
              {[
                "Деталь / заказ",
                "Запрошено",
                "Обещано всего",
                "Отказано",
                "Получено",
                "Сумма / действие",
              ].map((t) => (
                <th key={t}>{t}</th>
              ))}
            </tr>
          </thead>
          {Array.from(groups.entries()).map(([k, lines]) => {
            const t = totals(lines.map((l) => previews.get(l.id) ?? l));
            const incomplete = lines.some((l) => previews.get(l.id) === null);
            return (
              <tbody key={k}>
                <tr className="pr-group">
                  <td>
                    {lines[0].part} · {lines[0].kind}
                    <small>{lines[0].name}</small>
                  </td>
                  <td>{t.asked}</td>
                  <td>{lines.length === 1 ? quantity(lines[0], true) : incomplete ? "—" : t.promised}</td>
                  <td>{incomplete ? "—" : t.refused}</td>
                  <td>{t.received}</td>
                  <td>{amount(lines)}</td>
                </tr>
                {lines.map((l) => (
                  <tr key={l.id}>
                    <td>
                      ↳ Заказ {l.number}
                      {channels[l.invoice] && ` (${channels[l.invoice]})`}
                    </td>
                    <td>{l.asked}</td>
                    <td>{quantity(l)}</td>
                    <td className={(previews.get(l.id)?.refused ?? 0) > l.refused ? "pr-warning" : undefined}>
                      {previews.has(l.id) ? previews.get(l.id)?.refused ?? "—" : l.refused}
                    </td>
                    <td>{l.received}</td>
                    <td>
                      {sent && previews.has(l.id) ? (
                        <button className="pr-link" disabled={busy || stale} onClick={() => changePromise(l)}>
                          Сбросить строку
                        </button>
                      ) : sent && (
                        <button
                          className="pr-link"
                          disabled={busy || !!changes}
                          onClick={() => setAnswer({ ...l, version: doc.version })}
                        >
                          Ответ / приёмка
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            );
          })}
        </table>
        {draft && (
          <p>
            Черновик резервирует выбранное количество. Скачивание Excel не
            меняет статус заявки.
          </p>
        )}
        {sent && (
          <p>
            Приёмка и отказы учитываются в закупках ERP. Приход товаров оформляется в 1С отдельно.
          </p>
        )}
      </div>
      {changes && (
        <div className="pr-foot">
          <Notice error={saveError} />
          <div className="pr-tools">
            <div className="pr-promise-summary" aria-live="polite">
              {stale ? <b className="pr-warning">Заявка изменилась. Сбросьте правки и проверьте новые данные.</b>
                : invalid ? <b className="pr-warning">Проверьте выделенные количества.</b>
                : <b>Изменено строк · {pending.length} · Обещано {sum(pending, (l) => l.promised)} шт.</b>}
              {extraRefused > 0 && (
                <small className="pr-warning">В отказ перейдёт {extraRefused} шт. После сохранения уменьшить отказ нельзя.</small>
              )}
            </div>
            <Button variant="default" disabled={busy} onClick={() => {
              setChanges(undefined);
              setSaveError(undefined);
              if (stale) void refresh();
            }}>Сбросить</Button>
            <Button color="teal" loading={busy} disabled={invalid || stale} onClick={savePromises}>
              Сохранить ответ
            </Button>
          </div>
        </div>
      )}
      {draft && (
        <div className="pr-tools">
          <Button
            loading={busy}
            leftSection={<Truck size={16} />}
            onClick={() => {
              if (
                confirm(
                  "Поставщику уже передали заявку? ERP отметит её как отправленную. Заказы, полностью распределённые по отправленным заявкам, перейдут в 1С из «Заказ принят» в «Ждём товары». Поставщику ничего не отправится.",
                )
              )
                post("sent");
            }}
          >
            Отметить отправку
          </Button>
          <Button
            color="red"
            variant="subtle"
            disabled={busy}
            onClick={() => {
              if (confirm("Отменить черновик и освободить все его резервы?"))
                post("cancel");
            }}
          >
            Отменить заявку
          </Button>
        </div>
      )}
      {answer && (
        <Modal
          opened
          onClose={() => { if (!busy) setAnswer(undefined); }}
          title="Ответ и приёмка"
          centered
        >
          <form onSubmit={submit}>
            <fieldset className="pr pr-answer" disabled={busy}>
              <AnswerFields line={answer} channel={channels[answer.invoice]} />
            </fieldset>
            <Notice error={error} />
          </form>
        </Modal>
      )}
    </>
  );
}
export function Procurement({
  directory,
  user,
}: {
  directory: boolean;
  user: User;
}) {
  const cache = useQueryClient();
  const saved = useReloadPosition(
    user.id, "procurement", (): { vendorId: number; docId: number } => ({ vendorId, docId }),
  );
  const [vendorId, setVendorId] = useState(saved?.vendorId ?? 0),
    [docId, setDocId] = useState(saved?.docId ?? 0);
  const [deleting, setDeleting] = useState<DeleteTarget>();
  const [editVendor, setEditVendor] = useState(false),
    [editing, setEditing] = useState(false);
  const vendors = useQuery({
    queryKey: ["supply", "suppliers", user.id],
    queryFn: () => api<Directory>(root + "/suppliers/refresh", "POST"),
    refetchOnWindowFocus: false,
    retry: false,
    gcTime: 0,
  });
  const request = useQuery({
    queryKey: ["supply", "doc", docId],
    queryFn: () => api<Doc>(root + "/requests/" + docId),
    enabled: !!docId,
    refetchInterval: (query) =>
      query.state.data?.status_updates?.some((u) => u.state === "pending") &&
      query.state.dataUpdateCount < 60 ? 2000 : false,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const refresh = async () => {
    await cache.invalidateQueries({ queryKey: ["supply"] });
  };
  const vendor = vendors.data?.items.find((s) => s.id === vendorId);
  const closeDoc = () => {
    setDocId(0);
    setEditing(false);
  };
  const start = () => setEditing(true);
  const doc = request.data;
  if (!vendors.data)
    return vendors.error ? (
      <div className="pr">
        <Notice error={vendors.error} />
        <Button
          onClick={() => void vendors.refetch()}
          loading={vendors.isFetching}
        >
          Повторить
        </Button>
      </div>
    ) : (
      <Loader size="sm" />
    );
  const dir = vendors.data;
  if (docId && !doc)
    return (
      <div className="pr">
        <Button variant="default" onClick={closeDoc}>
          К списку
        </Button>
        {request.error ? (
          <Notice error={request.error} />
        ) : (
          <Loader size="sm" />
        )}
      </div>
    );
  return (
    <div className="pr">
      <Notice error={vendors.error} />
      {dir.onec_error && (
        <Alert color="orange" role="alert">
          {dir.onec_error}{" "}
          {directory && !vendor ? (
            ""
          ) : (
            <Button
              size="xs"
              variant="subtle"
              loading={vendors.isFetching}
              onClick={() => void vendors.refetch()}
            >
              Повторить
            </Button>
          )}
        </Alert>
      )}
      {editing ? (
        <Editor
          {...{ user, dir, vendor, doc }}
          loading={vendors.isFetching}
          reload={() => {
            void vendors
              .refetch()
              .then(() =>
                Promise.all([
                  cache.invalidateQueries({ queryKey: ["supply", "pick"] }),
                  cache.invalidateQueries({ queryKey: ["supply", "orders"] }),
                ]),
              );
          }}
          done={async (id) => {
            if (docId) await request.refetch();
            setDocId(id);
            setEditing(false);
            void refresh();
          }}
          cancel={() => setEditing(false)}
        />
      ) : doc ? (
        <DocumentView
          remove={dir.allow_request_deletion ? setDeleting : undefined}
          doc={doc}
          supplier={dir.items.find((s) => s.id === doc.supplier_id)!}
          back={closeDoc}
          refresh={refresh}
          edit={() => setEditing(true)}
        />
      ) : directory && !vendor ? (
        <VendorList
          items={dir.items}
          loading={vendors.isFetching}
          refresh={() => void vendors.refetch()}
          open={(id) => {
            setVendorId(id);
            if (dir.items.find((v) => v.id === id)?.onec_id)
              void vendors.refetch();
          }}
          create={() => setEditVendor(true)}
        />
      ) : (
        <>
          {vendor && directory && (
            <>
              <div>
                <Button
                  variant="default"
                  size="xs"
                  onClick={() => setVendorId(0)}
                >
                  ← К поставщикам
                </Button>
              </div>
              <VendorInfo
                vendor={vendor}
                edit={() => setEditVendor(true)}
                refresh={() => void vendors.refetch()}
                loading={vendors.isFetching}
              />
            </>
          )}
          {!vendor && !dir.items.some((v) => productTypes(v).length) && !dir.onec_error && (
            <Alert>
              {dir.items.some((v) => v.onec && !v.onec.product_types)
                ? "Обновите расширение «Коравто» в 1С для подбора по типам товаров."
                : "Для подбора заполните «Типы товаров поставщика» в карточке контрагента в 1С."}
            </Alert>
          )}
          <RequestList
            remove={dir.allow_request_deletion ? setDeleting : undefined}
            vendor={directory ? vendor : undefined}
            open={setDocId}
            create={start}
          />
        </>
      )}
      {deleting && dir.allow_request_deletion && (
        <DeleteRequestDialog
          target={deleting}
          close={() => setDeleting(undefined)}
          deleted={() => {
            setDeleting(undefined);
            closeDoc();
            void cache.invalidateQueries({
              queryKey: ["supply"],
              predicate: (query) => query.queryKey[1] !== "doc",
            });
          }}
        />
      )}
      {editVendor && (
        <VendorEdit
          vendor={vendor}
          onClose={() => setEditVendor(false)}
          onSave={async (id) => {
            await vendors.refetch();
            setVendorId(id);
            setEditVendor(false);
            if (!directory) setEditing(true);
          }}
        />
      )}
    </div>
  );
}
