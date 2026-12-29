import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Modal, Textarea } from "@mantine/core";
import { api, DraftValueQuestionError, type DraftValueQuestion } from "./api";
import { languageName, SendLanguageMenu } from "./MessageTools";
import "./order-drafts.css";

const warningLabels = { market: "Корейский рынок", rhd: "Правый руль", unit: "Агрегат" };
type OrderDraft = {
  id: string;
  number: string;
  text: string;
  english_text: string;
  language: string;
  client_language: string;
  client_text: string | null;
  expires_at: string;
  basis: {
    order_number: string;
    country: string;
    checked_at: string;
    lines: { line: number; part: string; description: string; kind: keyof typeof warningLabels }[];
  };
};
type DraftList = { items: OrderDraft[] };
type Props = {
  conversationId: string;
  managerLanguage: string;
  clientLanguage?: string;
  translateOutgoing: boolean;
  canWrite: boolean;
};

const dateTime = (iso: string) => new Date(iso).toLocaleString("ru-RU", {
  timeZone: "Asia/Seoul", dateStyle: "short", timeStyle: "short",
});
const describe = (e: unknown) => e instanceof Error ? e.message : String(e);

export function OrderDrafts(props: Props) {
  const { conversationId, managerLanguage } = props;
  const query = useQueryClient();
  // Share the assistant's WebSocket invalidations, never its inbound draft or editor state.
  const key = ["ai-draft", conversationId, "order-drafts", managerLanguage];
  const drafts = useQuery({
    queryKey: key,
    queryFn: () => api<DraftList>("/api/conversations/" + encodeURIComponent(conversationId) + "/order-drafts"),
    refetchInterval: 30000,
    gcTime: 0,
    retry: false,
  });
  const active = drafts.data?.items?.filter(d => Date.parse(d.expires_at) > Date.now()) || [];
  if (!active.length && !drafts.error) return null;
  function resolved(id: string) {
    query.setQueryData<DraftList>(key, data => data && { items: data.items.filter(d => d.id !== id) });
    void query.invalidateQueries({ queryKey: key });
    for (const name of ["messages", "conversation", "conversations", "conversation-counts"])
      void query.invalidateQueries({ queryKey: [name] });
  }
  return <section className="crm-order-drafts" aria-label="Черновики по заказам">
    {drafts.error && <Button size="compact-xs" color="red" variant="subtle"
      title={describe(drafts.error)} onClick={() => void drafts.refetch()}>
      Обновить черновики по заказам
    </Button>}
    {active.map(item => <OrderDraftButton key={item.id} {...props} item={item} resolved={resolved} />)}
  </section>;
}

function OrderDraftButton({ item, clientLanguage, translateOutgoing, managerLanguage, canWrite, resolved }:
  Props & { item: OrderDraft; resolved: (id: string) => void }) {
  const [opened, setOpened] = useState(false);
  const [editing, setEditing] = useState<{text: string; original: string; language: string}>();
  const [choice, setChoice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [question, setQuestion] = useState<DraftValueQuestion>();
  const [rejecting, setRejecting] = useState(false);
  const title = "По заказу №" + item.number;
  const source = editing?.language || item.language;
  const client = clientLanguage && clientLanguage !== "auto" ? clientLanguage : item.client_language || "en";
  const defaultLanguage = translateOutgoing ? client : source;
  const target = choice === "original" ? source : choice === "client" ? client : choice || defaultLanguage;
  const edited = editing && editing.text !== editing.original;
  const { basis } = item;
  function close() {
    if (busy) return;
    setOpened(false);
    setQuestion(undefined);
    setRejecting(false);
  }
  async function act(action: "send" | "reject", confirmation?: string) {
    if (busy || !canWrite) return;
    if (Date.parse(item.expires_at) <= Date.now()) {
      resolved(item.id);
      return;
    }
    setBusy(true);
    setError("");
    setQuestion(undefined);
    try {
      await api("/api/order-drafts/" + encodeURIComponent(item.id) + "/" + action, "POST",
        action === "reject" ? {} : {
          source_language: source,
          target_language: target,
          ...(editing && edited ? { final_text: editing.text } : {}),
          ...(confirmation ? { value_confirmation: confirmation } : {}),
        });
      resolved(item.id);
    } catch (e) {
      if (e instanceof DraftValueQuestionError) setQuestion(e.question);
      else setError(describe(e));
    } finally {
      setBusy(false);
    }
  }
  return <>
    <Button size="compact-xs" color="teal" variant="light" onClick={() => setOpened(true)}>
      {title}
    </Button>
    <Modal opened={opened} onClose={close} title={title} size="lg" closeOnClickOutside={!busy}
      closeButtonProps={{ "aria-label": "Закрыть черновик по заказу" }}>
      <div className="crm-order-draft">
        {source !== managerLanguage && <Alert color="orange">Перевод на язык менеджера недоступен. Проверьте текст и язык отправки.</Alert>}
        {editing ? <Textarea label={"Текст клиенту · " + languageName(source)} dir="auto"
          autosize minRows={4} maxRows={14} maxLength={10000} value={editing.text}
          disabled={busy || rejecting || !!question}
          onChange={e => setEditing({ ...editing, text: e.currentTarget.value })} />
          : <p dir="auto">{item.text}</p>}
        {!edited && source !== "en" && item.english_text && <details>
          <summary>Английский эталон</summary>
          <p dir="auto">{item.english_text}</p>
        </details>}
        {!edited && item.client_text && item.client_language !== source && item.client_language !== "en" &&
          <details><summary>Клиенту · {languageName(item.client_language)}</summary>
            <p dir="auto">{item.client_text}</p></details>}
        <details>
          <summary>На чём основан ответ</summary>
          <p>Заказ №{basis.order_number} · {basis.country} · Проверено {dateTime(basis.checked_at)} по Сеулу</p>
          <ul>{basis.lines.map((line, i) => <li key={i}>
            Строка {line.line} · {line.part} — {line.description} · {warningLabels[line.kind]}
          </li>)}</ul>
          <small>Доступен до {dateTime(item.expires_at)} по Сеулу</small>
        </details>
        {error && <Alert color="red" style={{ whiteSpace: "pre-line" }}>{error}</Alert>}
        {canWrite && (question ? <>
          <Alert color="orange" title={question.warnings?.length ? "Проверьте текст перед отправкой" : "Числа в тексте отличаются от черновика"}>
            {question.warnings?.map(w => <p key={w}>{w}</p>)}
            {!!question.removed.length && <p>Убрано из черновика: {question.removed.join(", ")}</p>}
            {!!question.added.length && <p>Добавлено вами: {question.added.join(", ")}</p>}
          </Alert>
          <div className="ai-actions">
            <Button size="xs" variant="light" onClick={() => setQuestion(undefined)}>Вернуться к тексту</Button>
            <Button size="xs" onClick={() => void act("send", question.confirmation)}>{question.warnings?.length ? "Отправить так" : "Подтвердить отправку"}</Button>
          </div>
        </> : rejecting ? <>
          <p>Отклонить этот черновик? Повторно он не появится.</p>
          <div className="ai-actions">
            <Button size="xs" disabled={busy} variant="light" onClick={() => setRejecting(false)}>Вернуться к тексту</Button>
            <Button size="xs" color="red" loading={busy} onClick={() => void act("reject")}>Подтвердить отклонение</Button>
          </div>
        </> : <div className="ai-actions">
          <div className="crm-send-group">
            <Button size="xs" loading={busy} disabled={!(editing?.text ?? item.text).trim()}
              onClick={() => void act("send")}>Отправить · {languageName(target)}</Button>
            <SendLanguageMenu value={choice} onChange={setChoice} disabled={busy}
              managerLanguage={source} clientLanguage={client} defaultLanguage={defaultLanguage} />
          </div>
          <Button size="xs" disabled={busy} variant="light" onClick={() => {
            setError("");
            setEditing(editing ? undefined : { text: item.text, original: item.text, language: item.language });
          }}>{editing ? "Отменить правку" : "Изменить"}</Button>
          <Button size="xs" color="red" disabled={busy} variant="subtle"
            onClick={() => setRejecting(true)}>Отклонить</Button>
        </div>)}
      </div>
    </Modal>
  </>;
}
