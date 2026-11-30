import { useState } from "react";
import { Mail, MessageCircle } from "lucide-react";
import { openConversation } from "./customer-api";
import { Menu, Popover } from "@mantine/core";
import { useQueryClient } from "@tanstack/react-query";
import { api, type Conversation } from "./api";

const onecCustomerLogo = new URL("./assets/onec-customer.svg", import.meta.url).href;
export const kinds = { retail: "Розничный", partner: "Партнёр (B2B)", cart: "Брошенные корзины" };
export function orders(count: number) {
  const word = new Intl.PluralRules("ru").select(count);
  return (
    count +
    " " +
    (word === "one" ? "заказ" : word === "few" ? "заказа" : "заказов")
  );
}
export function CustomerMarks({
  c,
  compact = false,
}: {
  c: Conversation;
  compact?: boolean;
}) {
  const n = c.order_count;
  const partner = c.customer_type === "partner";
  return (
    <>
      {c.is_onec_customer && (
        <span className="crm-onec-mark" role="img" title="Клиент 1С" aria-label="Клиент 1С">
          <img src={onecCustomerLogo} alt="" width={compact ? 25 : 30} height={compact ? 15 : 18} />
        </span>
      )}
      {!!c.linked_dialogs?.length && <ChannelLink links={c.linked_dialogs} />}
      {n != null && n >= 2 && !(compact && partner) && (
        <Mark label="★" tip={"Постоянный клиент: " + orders(n)} />
      )}
      {partner && <Mark label="B2B" tip="Партнёр (B2B), оптовые заказы" />}
      {!compact && n === 1 && (
        <Mark label="1 заказ" tip="Новый клиент: 1 заказ" />
      )}
    </>
  );
}
function ChannelLink({links}: {links: NonNullable<Conversation["linked_dialogs"]>}) {
  const email = links[0].channel === "email";
  const label = email ? "Диалог в почте" : "Диалог в WhatsApp";
  const icon = email ? <Mail size={15} /> : <MessageCircle size={15} />;
  if (links.length === 1) return <button className="crm-mark" title={label + " · " + links[0].label}
    aria-label={label} onClick={() => openConversation(links[0].id, links[0].channel)}>{icon}</button>;
  return <Menu withinPortal><Menu.Target><button className="crm-mark" title={label} aria-label={label}>{icon}</button></Menu.Target>
    <Menu.Dropdown>{links.map(item => <Menu.Item key={item.id} onClick={() => openConversation(item.id, item.channel)}>{item.label}</Menu.Item>)}</Menu.Dropdown></Menu>;
}

function Mark({ label, tip }: { label: string; tip: string }) {
  const [open, setOpen] = useState(false);
  return (
    <Popover
      opened={open}
      onChange={setOpen}
      withArrow
      shadow="sm"
      withinPortal
    >
      <Popover.Target>
        <button
          className={"crm-mark" + (label === "1 заказ" ? " neutral" : "")}
          title={tip}
          aria-label={tip}
          onClick={(e) => {
            e.stopPropagation();
            setOpen(!open);
          }}
        >
          {label}
        </button>
      </Popover.Target>
      <Popover.Dropdown>{tip}</Popover.Dropdown>
    </Popover>
  );
}
export function CustomerFields({ c }: { c: Conversation }) {
  const query = useQueryClient(),
    [error, setError] = useState("");
  const n = c.order_count;
  return (
    <>
      <div className="crm-detail-row">
        <span>Статус:</span>
        <b>
          {n == null
            ? "Нет данных · —"
            : (n === 0 ? "Лид" : n === 1 ? "Новый" : "Постоянный") +
              " · " +
              orders(n)}
        </b>
      </div>
      {c.customer_id && (
        <label className="crm-detail-row">
          <span>Тип:</span>
          <select
            aria-label="Тип клиента"
            value={c.customer_type || "retail"}
            onChange={async (e) => {
              try {
                const res = await api<{ customer_type: keyof typeof kinds }>(
                  "/api/customers/" + c.customer_id + "/type",
                  "PUT",
                  { customer_type: e.target.value },
                );
                query.setQueryData(
                  ["conversation", c.id],
                  (old?: Conversation) => old && { ...old, ...res },
                );
                for (const key of [
                  "conversations",
                  "conversation-counts",
                  "customer",
                  "customers",
                ])
                  void query.invalidateQueries({ queryKey: [key] });
                setError("");
              } catch (err) {
                setError(String(err));
              }
            }}
          >
            {Object.entries(kinds).map(([key, val]) => (
              <option key={key} value={key}>
                {val}
              </option>
            ))}
          </select>
        </label>
      )}
      {error && <small role="alert">{error}</small>}
    </>
  );
}
