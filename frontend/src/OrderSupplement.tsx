import { useState } from "react";
import { Alert, Button, Checkbox, Group, Loader, Modal, NativeSelect, Textarea, TextInput } from "@mantine/core";
import { useMutation, useQuery } from "@tanstack/react-query";
import { ReceiptText, RefreshCw, Send } from "lucide-react";
import { api } from "./api";
import "./order-supplement.css";

type Fields = {
  number: string;
  channel: string;
  client: string;
  email: string;
  reason: string;
  purpose: string;
  amount: string;
  note: string;
};
type Current = Fields & {
  id: string;
  can_write: boolean;
  version: string;
  reasons: { id: string; name: string }[];
  reason_id: string | null;
  invoice_id: string;
  status: string;
  sent: boolean;
  letter_sent: boolean;
};
type Preview = Fields & { letter: string; token: string; previous_invoice_id: string };
type Draft = Pick<Current, "version" | "reason_id" | "amount" | "purpose" | "note">;
type Result = { message: string; warning: boolean };
type Props = { orderId: string; number: string; refresh: () => void };

function dollars(input: string) {
  const match = input.trim().match(/^(\d{1,8})(?:[,.](\d{1,2}))?$/);
  if (!match || !/[1-9]/.test(input)) return "";
  return match[1].replace(/^0+(?=\d)/, "") + "." + (match[2] ?? "").padEnd(2, "0");
}

function Invoice({ data }: { data: Fields }) {
  return <dl className="os-invoice">
    <dt>Заказ</dt><dd>{[data.number, data.channel].filter(Boolean).join(" · ")}</dd>
    <dt>Клиент</dt><dd>{data.client} · {data.email}</dd>
    <dt>Причина</dt><dd>{data.reason || "—"}</dd>
    <dt>Назначение</dt><dd>{data.purpose || "—"}</dd>
    {data.note && <><dt>Комментарий</dt><dd>{data.note}</dd></>}
    <dt>К доплате</dt><dd><strong>{dollars(data.amount) || data.amount} USD</strong></dd>
  </dl>;
}

function Editor({ current, preview, pending, error, reload }: {
  current: Current;
  preview: (fields: Draft) => void;
  pending: boolean;
  error: Error | null;
  reload: () => void;
}) {
  const existing = !!current.invoice_id || current.sent;
  const [reason, setReason] = useState(!existing && current.reasons.some(r => r.id === current.reason_id)
    ? current.reason_id! : "");
  const [amount, setAmount] = useState(existing ? "" : dollars(current.amount));
  const [purpose, setPurpose] = useState(existing ? "" : current.purpose);
  const [note, setNote] = useState(existing ? "" : current.note);
  const value = dollars(amount);
  const ready = reason && purpose.trim() && value && !pending;
  const blocked = !current.can_write ? "У вас нет прав на оформление доплаты."
    : !current.email ? "Для отправки заполните email получателя в заказе 1С."
    : !current.reasons.length ? "В справочнике 1С нет доступных причин доплаты." : "";
  return <>
    {existing && <div className="os-existing">
      <b>Последний счёт · {current.status || (current.sent ? "Отправлен" : "Создан")}</b>
      <Invoice data={current} />
      <small>PayPal {current.invoice_id} · {current.sent ? "Счёт отправлен" : "Отправка счёта не подтверждена"}
        {" · "}{current.letter_sent ? "Письмо отправлено" : "Отправка письма не подтверждена"}</small>
    </div>}
    <form className="os-fields" onSubmit={event => {
      event.preventDefault();
      if (!blocked && ready) preview({ version: current.version, reason_id: reason, purpose: purpose.trim(), amount: value, note: note.trim() });
    }}>
      {blocked ? <Alert color="orange" role="status">{blocked}</Alert> : <>
        <div>
          <b>{existing ? "Новый счёт на доплату" : "Счёт PayPal"}</b>
          <div className="os-recipient">{current.client} · {current.email}</div>
        </div>
        <div className="os-row">
          <NativeSelect label="Причина доплаты" required value={reason} disabled={pending}
            onChange={event => setReason(event.currentTarget.value)}
            data={[{ value: "", label: "Выберите причину" }, ...current.reasons.map(r => ({ value: r.id, label: r.name }))]} />
          <TextInput label="Сумма, USD" inputMode="decimal" placeholder="0,00" required value={amount}
            autoComplete="off" disabled={pending} onChange={event => setAmount(event.currentTarget.value)}
            error={amount && !value ? "От 0,01 до 99 999 999,99 USD, до двух знаков после запятой." : undefined} />
        </div>
        <TextInput label="Назначение платежа" description="Клиент увидит это название в счёте PayPal."
          maxLength={200} required value={purpose} disabled={pending} onChange={event => setPurpose(event.currentTarget.value)} />
        <Textarea label="Комментарий к счёту" maxLength={400} rows={2} value={note}
          disabled={pending} onChange={event => setNote(event.currentTarget.value)} />
        {error && <Alert color="red" role="alert">{error.message}</Alert>}
      </>}
      <Group justify="space-between">
        <Button type="button" size="xs" variant="subtle" color="gray" disabled={pending} onClick={reload}
          leftSection={<RefreshCw size={14} />}>Обновить из 1С</Button>
        {!blocked && <Button type="submit" color="teal" disabled={!ready} loading={pending}>Предпросмотр</Button>}
      </Group>
    </form>
  </>;
}

export function OrderSupplement({ orderId, number, refresh }: Props) {
  const [open, setOpen] = useState(false);
  const [replace, setReplace] = useState(false);
  const path = "/api/onec-orders/" + orderId + "/supplement";
  const current = useQuery({
    queryKey: ["order-supplement", orderId],
    queryFn: () => api<Current>(path),
    enabled: open, retry: false, gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
  const preview = useMutation({
    mutationFn: (fields: Draft) => api<Preview>(path + "/preview", "POST", fields),
    retry: false, gcTime: 0, networkMode: "always",
  });
  const shown = preview.data;
  const confirm = useMutation({
    mutationFn: () => api<Result>(path + "/confirm", "POST", { token: shown!.token, confirmed: true, replace }),
    retry: false, gcTime: 0, networkMode: "always",
    onSettled: () => {
      preview.reset();
      setReplace(false);
      refresh();
    },
  });
  const busy = confirm.isPending || preview.isPending;
  function reset() {
    preview.reset();
    confirm.reset();
    setReplace(false);
  }
  function close() {
    if (busy) return;
    setOpen(false);
    reset();
  }
  function reload() {
    reset();
    void current.refetch();
  }
  return <>
    <Button size="sm" variant="default" leftSection={<ReceiptText size={17} />} onClick={() => setOpen(true)}>
      Доплата
    </Button>
    <Modal opened={open} onClose={close} title={"Доплата по заказу " + number} size={600}
      closeOnClickOutside={!busy} closeOnEscape={!busy} withCloseButton={!busy} centered>
      <div className="os-body">
        {confirm.data || confirm.error ? <>
          {confirm.data
            ? <Alert role="status" color={confirm.data.warning ? "orange" : "teal"}>{confirm.data.message}</Alert>
            : <Alert role="alert" color="red">{confirm.error?.message} Проверьте статус счёта перед новой отправкой.</Alert>}
          <Group justify="flex-end">
            <Button variant="default" onClick={reload}>Обновить из 1С</Button>
            <Button color="teal" onClick={close}>К заказу</Button>
          </Group>
        </> : current.isFetching ? <Group role="status"><Loader size="xs" /> Получаем данные из 1С…</Group>
        : current.isError || !current.data || current.data.id !== orderId ? <Alert role="alert" color="orange">
          {current.error?.message || "1С не вернула данные этого заказа."}
          <Button variant="default" size="xs" ml="sm" onClick={reload}>Повторить</Button>
        </Alert> : <>
          <div hidden={!!shown}>
            <Editor key={current.data.version} current={current.data} preview={preview.mutate}
              error={preview.error} pending={preview.isPending} reload={reload} />
          </div>
          {shown && <>
            <b>Проверьте счёт PayPal перед отправкой</b>
            <Invoice data={shown} />
            {shown.letter ? <div>
              <b>Отдельное письмо клиенту</b>
              <div className="os-letter">{shown.letter}</div>
            </div> : <Alert color="orange" role="status">
              У выбранной причины нет шаблона письма. Клиент получит только счёт PayPal.
            </Alert>}
            {shown.previous_invoice_id && <Alert color="orange">
              <Checkbox checked={replace} onChange={event => setReplace(event.currentTarget.checked)}
                disabled={busy} label={"Подтверждаю создание нового счёта. Предыдущий счёт " +
                  shown.previous_invoice_id + " не будет отменён."} />
            </Alert>}
            <Group justify="space-between">
              <Button variant="default" disabled={busy} onClick={reset}>Изменить</Button>
              <Button color="teal" leftSection={<Send size={16} />} loading={confirm.isPending}
                disabled={busy || !shown.token || (!!shown.previous_invoice_id && !replace)}
                onClick={() => confirm.mutate()}>{shown.letter ? "Отправить счёт и письмо" : "Отправить счёт"}</Button>
            </Group>
          </>}
        </>}
      </div>
    </Modal>
  </>;
}
