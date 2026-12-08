import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Modal,
  Combobox,
  useCombobox,
  Textarea,
  TextInput,
} from "@mantine/core";
import { useTranslation } from "react-i18next";
import { api, type Conversation } from "./api";
import "./v1-i18n";
import { useTemplates, TemplateFill, OrderNumberInput } from "./ReplyTemplates";

type Reply = { id: string; title: string; body: string; version: number };
const fail = (e: unknown) => (e instanceof Error ? e.message : String(e));
const useReplies = () =>
  useQuery({
    queryKey: ["quick-replies"],
    queryFn: () => api<Reply[]>("/api/quick-replies"),
    staleTime: 30000,
  });
export function QuickReplySettings() {
  const { t } = useTranslation("v1");
  const query = useQueryClient();
  const data = useReplies();
  const [edit, setEdit] = useState<Reply | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  async function save(remove = false) {
    if (!edit) return;
    setBusy(true);
    setError("");
    try {
      await api(
        "/api/quick-replies" +
          (edit.id ? "/" + edit.id : "") +
          (remove ? "?version=" + edit.version : ""),
        remove ? "DELETE" : edit.id ? "PUT" : "POST",
        remove ? undefined : edit,
      );
      setEdit(null);
      await query.invalidateQueries({ queryKey: ["quick-replies"] });
    } catch (e) {
      setError(fail(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="surface settings-card">
      <h3>{t("quickReplies")}</h3>
      <p>{t("placeholders")}</p>
      {data.error && <Alert color="red">{fail(data.error)}</Alert>}
      <Button
        onClick={() => {
          setError("");
          setEdit({ id: "", title: "", body: "", version: 1 });
        }}
      >
        {t("addReply")}
      </Button>
      {data.data?.map((r) => (
        <div className="setting-row" key={r.id}>
          <div style={{ minWidth: 0 }}>
            <b>{r.title}</b>
            <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              {r.body}
            </p>
          </div>
          <Button
            variant="light"
            onClick={() => {
              setError("");
              setEdit(r);
            }}
          >
            {t("edit")}
          </Button>
        </div>
      ))}
      <Modal
        closeButtonProps={{ "aria-label": t("close") }}
        opened={!!edit}
        onClose={() => setEdit(null)}
        title={t("quickReplies")}
      >
        {edit && (
          <>
            <TextInput
              required
              label={t("title")}
              value={edit.title}
              onChange={(e) =>
                setEdit({ ...edit, title: e.currentTarget.value })
              }
              maxLength={100}
            />
            <Textarea
              mt="sm"
              label={t("replyText")}
              value={edit.body}
              onChange={(e) =>
                setEdit({ ...edit, body: e.currentTarget.value })
              }
              maxLength={10000}
              minRows={5}
              autosize
            />
            <p>{t("placeholders")}</p>
            {error && <Alert color="red">{error}</Alert>}
            <Button
              loading={busy}
              disabled={!edit.title.trim() || !edit.body.trim()}
              onClick={() => void save()}
            >
              {t("save")}
            </Button>
            {edit.id && (
              <Button
                ml="sm"
                color="red"
                variant="subtle"
                disabled={busy}
                onClick={() => {
                  if (window.confirm(t("deleteReply"))) void save(true);
                }}
              >
                {t("delete")}
              </Button>
            )}
          </>
        )}
      </Modal>
    </section>
  );
}
type ReplyOption = { id: string; title: string; body: string };

function ReplyList({
  options,
  initialSearch,
  onChoose,
  loading,
}: {
  options: ReplyOption[];
  initialSearch: string;
  onChoose: (id: string) => void;
  loading: boolean;
}) {
  const { t } = useTranslation("v1");
  const [search, setSearch] = useState(initialSearch);
  const store = useCombobox({ opened: true, loop: false });
  const query = search.trim().toLocaleLowerCase();
  const matches = options.filter((r) =>
    r.title.toLocaleLowerCase().includes(query),
  );
  const first = matches[0]?.id;
  const { selectFirstOption } = store;
  useEffect(() => {
    selectFirstOption();
  }, [first, query, selectFirstOption]);

  return (
    <Combobox store={store} onOptionSubmit={onChoose}>
      <Combobox.EventsTarget
        withExpandedAttribute
        data-mantine-stop-propagation="false"
      >
        <TextInput
          role="combobox"
          data-autofocus
          aria-label={t("findReply")}
          placeholder={t("findReply")}
          value={search}
          onChange={(e) => setSearch(e.currentTarget.value)}
        />
      </Combobox.EventsTarget>
      <Combobox.Options
        className="quick-reply-list"
        aria-label={t("quickReplies")}
      >
        {matches.map((r) => (
          <Combobox.Option key={r.id} value={r.id}>
            <strong>{r.title}</strong>
            <span className="quick-reply-excerpt">{r.body}</span>
          </Combobox.Option>
        ))}
        {!matches.length && (
          <Combobox.Empty>
            {t(loading ? "loadingReplies" : "noReplies")}
          </Combobox.Empty>
        )}
      </Combobox.Options>
    </Combobox>
  );
}

export function QuickReplyPicker({
  conversation,
  orderNumbers,
  text,
  sourceLanguage,
  onInsert,
}: {
  conversation: Conversation;
  orderNumbers: string[];
  text: string;
  sourceLanguage: string;
  onInsert: (
    text: string,
    language?: string,
    proof?: string,
    inserted?: string,
  ) => void;
}) {
  const { t } = useTranslation("v1");
  const data = useReplies();
  const templates = useTemplates();
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [orderOverride, setOrderOverride] = useState<string | null>(null);
  const order = orderOverride ?? orderNumbers[0] ?? "";
  const reply = data.data?.find((r) => r.id === selected);
  const item = templates.data?.find((r) => r.code === selected);
  const needsOrder = !!reply?.body.includes("{номер_заказа}");
  const name = conversation.display_name || conversation.name || "";
  const validName = !!name && name !== conversation.phone;
  const expanded =
    reply?.body
      .replaceAll("{имя}", () => (validName ? name : "{имя}"))
      .replaceAll("{номер_заказа}", () => order.trim() || "{номер_заказа}") ||
    "";
  const ready =
    !!reply &&
    (!needsOrder || !!order.trim()) &&
    (!reply.body.includes("{имя}") || validName);
  const slash = text.startsWith("/") && !text.includes("\n");

  function close() {
    setOpen(false);
    setSelected(null);
    setOrderOverride(null);
    if (slash) onInsert("");
  }
  function insert(value: string, language?: string, proof?: string) {
    if (language && !slash && text.trim() && sourceLanguage !== language)
      return;
    onInsert(
      (slash || !text ? "" : text + "\n") + value,
      language,
      proof,
      value,
    );
    setOpen(false);
    setSelected(null);
    setOrderOverride(null);
  }
  return (
    <>
      <Button
        size="xs"
        variant="subtle"
        title="Быстрые ответы · /"
        onClick={() => setOpen(true)}
      >
        {t("quickReplies")}
      </Button>
      {(open || slash) && !item && (
        <Modal
          opened
          size="lg"
          yOffset="3dvh"
          onClose={close}
          title={reply?.title ?? t("quickReplies")}
          closeButtonProps={{ "aria-label": t("close") }}
        >
          {reply ? (
            <>
              {needsOrder && (
                <OrderNumberInput
                  orderNumbers={orderNumbers}
                  value={order}
                  onChange={setOrderOverride}
                />
              )}
              <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                {expanded}
              </p>
              {reply.body.includes("{имя}") && !validName && (
                <p>{t("missingName")}</p>
              )}
              <Button
                size="xs"
                disabled={!ready}
                onClick={() => insert(expanded)}
              >
                {t("insert")}
              </Button>
              <Button
                size="xs"
                variant="subtle"
                onClick={() => setSelected(null)}
              >
                {t("quickReplies")}
              </Button>
            </>
          ) : (
            <ReplyList
              initialSearch={slash ? text.slice(1) : ""}
              options={[
                ...(templates.data || []).map((r) => ({
                  id: r.code,
                  title:
                    r.code +
                    " · " +
                    r.title +
                    " · " +
                    r.kind +
                    (r.review ? " · Проверить" : ""),
                  body: r.body,
                })),
                ...(data.data || []),
              ]}
              loading={templates.isPending || data.isPending}
              onChoose={(id) => {
                setOrderOverride(null);
                setSelected(id);
              }}
            />
          )}
          {templates.error && (
            <Alert color="red">{fail(templates.error)}</Alert>
          )}
          {data.error && <Alert color="red">{fail(data.error)}</Alert>}
        </Modal>
      )}
      {item && (
        <TemplateFill
          key={item.code}
          item={item}
          conversation={conversation}
          orderNumbers={orderNumbers}
          sourceLanguage={sourceLanguage}
          onClose={close}
          onInsert={insert}
          lockLanguage={!slash && !!text.trim()}
        />
      )}
    </>
  );
}
