import { useReloadPosition } from "./reloadPosition";
import { linkCustomerNumbers } from "./customer-markdown";
import { NumberLinks } from "./CustomerNumber";
import { memberOptions, type Member } from "./team";
import { openConversation } from "./customer-api";
import { DialogOrderDrawer } from "./OnecOrders";
import type { DialogOrder } from "./OneCCustomerDetails";
import Markdown from "react-markdown";
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useDebouncedValue } from "@mantine/hooks";
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Checkbox,
  Drawer,
  FileButton,
  Loader,
  Modal,
  MultiSelect,
  NumberInput,
  Select,
  Table,
  TagsInput,
  Textarea,
  TextInput,
} from "@mantine/core";
import {
  Bell, ChevronDown, ChevronUp, GripVertical, Pencil, Plus, Settings2,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { api, type Conversation, type User } from "./api";
import { taskLabel } from "./task-i18n";
import { ImageViewer, type DialogImage } from "./ImageViewer";
import { DraftAttachment, FileView, isImage, type TaskFile } from "./TaskFiles";
import { TaskOrderPicker } from "./TaskOrderPicker";
import {
  TaskDescriptionEditor,
  TaskDocument,
  pictureIds,
  type DocumentTree,
} from "./TaskDescription";
import { useTaskAutosave, readDraft } from "./task-autosave";
import { TaskComments, TaskReactions, type TaskComment } from "./TaskComments";
import "./tasks.css";
import { CustomerPicker } from "./CustomerPicker";
import { openCustomer } from "./customer-api";

type Status = {
  id: string;
  name: string;
  color: string;
  terminal: boolean;
  position: number;
};
type Board = {
  id: string;
  name: string;
  position: number;
  archived: boolean;
  statuses: Status[];
};
type Kind = { id: string; name: string; active: boolean; position: number };
type Task = {
  id: string;
  code: string;
  number: number;
  version: number;
  title: string;
  description: string;
  board_id: string;
  board_name: string;
  status_id: string;
  status: Status;
  type_id: string;
  type_name: string;
  priority: string;
  author_id: string;
  author_name: string;
  assignee_id: string | null;
  assignee_name: string;
  due_at: string | null;
  due_date_only: boolean;
  conversation_medium?: string;
  conversation_id: string | null;
  customer_name: string;
  customer_id: string | null;
  order_no: string;
  labels: string[];
  watchers: string[];
  attachment_ids: string[];
  created_at: string;
  updated_at: string;
  completed_at: string | null;
  overdue: boolean;
};
type Detail = Task & {
  description_doc?: DocumentTree | null;
  description_reactions?: TaskComment["reactions"];
  comments: TaskComment[];
  comment_emoji: string[];
  history: {
    id: string;
    user_name: string;
    changes: Record<string, [unknown, unknown]>;
    created_at: string;
  }[];
  attachments: TaskFile[];
};
type TaskPage = { items: Task[]; total: number };
type TaskEvent = {
  statusId?: string;
  boardId?: string;
  key?: string;
  conversation?: Conversation;
  customer?: { id: string; name: string };
};
type Notice = {
  id: string;
  kind: string;
  read_at: string | null;
  created_at: string;
  payload: {
    number?: number;
    conversation_id?: string;
    order_id?: string;
    order_number?: string;
    copy_body?: string;
    title: string;
    text: string;
  };
};
const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));
const options = (items: { id: string; name: string }[] | undefined) =>
  (items || []).map((x) => ({ value: x.id, label: x.name }));
export const openTask = (key: string) =>
  window.dispatchEvent(
    new CustomEvent<TaskEvent>("crm:task", { detail: { key } }),
  );
export const createTask = (
  conversation?: Conversation,
  customer?: { id: string; name: string },
  boardId?: string,
  statusId?: string,
) =>
  window.dispatchEvent(
    new CustomEvent<TaskEvent>("crm:task", {
      detail: { conversation, customer, boardId, statusId },
    }),
  );
const currentTask = () =>
  /^\/tasks\/(T-\d+)$/.exec(location.pathname)?.[1] || null;
function useCatalogs() {
  return {
    boards: useQuery({
      queryKey: ["boards"],
      queryFn: () => api<Board[]>("/api/boards"),
    }),
    types: useQuery({
      queryKey: ["task-types"],
      queryFn: () => api<Kind[]>("/api/task-types"),
    }),
    team: useQuery({
      queryKey: ["team"],
      queryFn: () => api<Member[]>("/api/team"),
    }),
    config: useQuery({
      queryKey: ["tasks-config"],
      queryFn: () => api<{ timezone: string }>("/api/tasks-config"),
    }),
  };
}
const dateText = (v: string | null, zone = "Asia/Seoul", dateOnly = false) =>
  v
    ? new Intl.DateTimeFormat("ru-RU", {
        timeZone: zone,
        dateStyle: "short",
        ...(dateOnly ? {} : { timeStyle: "short" as const }),
      }).format(new Date(v))
    : "—";
function wallTime(value: string, zone: string) {
  const parts = new Intl.DateTimeFormat("sv-SE", {
    timeZone: zone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(value));
  const p = Object.fromEntries(parts.map((x) => [x.type, x.value]));
  return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`;
}
function toIso(value: string, zone: string) {
  const target = Date.parse(value + ":00Z");
  let guess = target;
  for (let i = 0; i < 3; i++)
    guess +=
      target -
      Date.parse(wallTime(new Date(guess).toISOString(), zone) + ":00Z");
  if (wallTime(new Date(guess).toISOString(), zone) !== value)
    throw new Error(taskLabel("dateError"));
  return new Date(guess).toISOString();
}
function refresh(query: ReturnType<typeof useQueryClient>) {
  for (const key of [
    "task",
    "task-report",
    "notifications",
    "conversations",
    "conversation",
    "messages",
    "conversation-counts",
    "customer",
    "customers",
  ])
    void query.invalidateQueries({ queryKey: [key] });
  return query.invalidateQueries({ queryKey: ["tasks"] });
}

// The list of files in the detail response is unordered. Keep the saved paste order.
function orderedFiles(task?: Detail) {
  if (!task) return [];
  const order = task.attachment_ids || [];
  return [...task.attachments].sort(
    (a, b) => order.indexOf(a.id) - order.indexOf(b.id),
  );
}

type FormProps = {
  user: User;
  initialBoardId?: string;
  initialStatusId?: string;
  task?: Detail;
  conversation?: Conversation;
  customer?: { id: string; name: string };
  onDone: (task: Pick<Task, "id" | "version" | "code">) => void;
  onCancel: () => void;
};

function TaskForm(props: FormProps) {
  const catalogs = useCatalogs();
  for (const result of Object.values(catalogs)) {
    if (result.error)
      return <Alert color="red">{errorText(result.error)}</Alert>;
    if (result.isLoading) return <Loader />;
  }
  return <ReadyForm {...props} catalogs={catalogs} />;
}

function ReadyForm({
  user,
  task,
  conversation,
  customer,
  initialBoardId,
  initialStatusId,
  onDone,
  onCancel,
  catalogs,
}: FormProps & { catalogs: ReturnType<typeof useCatalogs> }) {
  const { t } = useTranslation("tasks");
  const { boards, types, team, config } = catalogs;
  const zone = config.data?.timezone || "Asia/Seoul";
  const query = useQueryClient();
  const first =
    boards.data?.find((b) => b.id === (task?.board_id || initialBoardId)) ||
    boards.data?.find((b) => !b.archived);
  const scope =
    task?.id ||
    [
      "new",
      initialBoardId,
      initialStatusId,
      conversation?.id,
      customer?.id,
    ].join(":");
  const draft = useTaskAutosave(
    "crm.task." + user.id + "." + scope,
    {
      title: task?.title || "",
      description: task?.description || "",
      doc: task?.description_doc,
      customerId:
        task?.customer_id || conversation?.customer_id || customer?.id || null,
      conversationId: task?.conversation_id || conversation?.id || null,
      boardId: first?.id || "",
      typeId: task?.type_id || types.data?.find((k) => k.active)?.id || "",
      statusId:
        task?.status_id || initialStatusId || first?.statuses[0]?.id || "",
      priority: task?.priority || "normal",
      assignee: task?.assignee_id || null,
      due: task?.due_at ? wallTime(task.due_at, zone) : "",
      dateOnly: task?.due_date_only ?? true,
      order: task?.order_no || conversation?.order_numbers[0] || "",
      watchers: task?.watchers || [],
      labels: task?.labels || [],
      attachments: orderedFiles(task),
      completion: "",
    },
    task,
    ({ due, dateOnly }) =>
      !due
        ? null
        : dateOnly
          ? new Date(
              Date.parse(toIso(due.slice(0, 10) + "T23:59", zone)) + 59999,
            ).toISOString()
          : toIso(due, zone),
    () => {
      void refresh(query);
    },
    onDone,
  );
  const { fields, update, loading, busy, error, status, saved, warning } =
    draft;
  const {
    boardId,
    customerId,
    title,
    description,
    doc,
    priority,
    assignee,
    due,
    dateOnly,
    order,
    watchers,
    labels,
    attachments,
    typeId,
    statusId,
    completion,
  } = fields;
  const board = boards.data?.find((b) => b.id === boardId);
  const [fileError, setFileError] = useState("");
  const [wasCompleted] = useState(!!task?.completed_at);
  function addFiles(files: File[]) {
    if (busy || !files.length) return [];
    if (
      files.length + attachments.length > 20 ||
      files.some((file) => !file.size || file.size > 10 * 1024 * 1024)
    ) {
      setFileError(t("commentFiles"));
      return [];
    }
    const added = files.map((local) => ({
      id: crypto.randomUUID(),
      name: local.name,
      size: local.size,
      url: "",
      local,
    }));
    setFileError("");
    update({ attachments: [...attachments, ...added] });
    return added;
  }
  if (loading) return <Loader />;
  return (
    <form
      className="task-form"
      onSubmit={(e) => {
        e.preventDefault();
        draft.finish();
      }}
    >
      <div className="task-draft-state">
        <span className="task-autosave" role="status">
          {status ||
            (task
              ? "Изменения сохраняются автоматически"
              : "После ввода заголовка задача создастся автоматически")}
        </span>
        {warning && <Alert color="orange">{warning}</Alert>}
        {error && (
          <Alert color="red" role="alert">
            {error}
            <Button
              type="submit"
              variant="subtle"
              size="compact-xs"
              disabled={busy}
            >
              Повторить
            </Button>
            <Button
              type="button"
              variant="subtle"
              size="compact-xs"
              disabled={busy}
              onClick={() => {
                if (
                  window.confirm(
                    "Удалить несохранённый черновик и загрузить данные с сервера?",
                  )
                ) {
                  draft.discard();
                  onCancel();
                  void refresh(query);
                }
              }}
            >
              Сбросить черновик
            </Button>
          </Alert>
        )}
      </div>
      <TextInput
        label={t("title")}
        value={title}
        onChange={(e) => update({ title: e.target.value })}
        autoFocus
        required
        maxLength={250}
        readOnly={busy}
      />
      <CustomerPicker
        value={customerId}
        onChange={(value) => update({ customerId: value, order: "" })}
        disabled={busy || !!(task?.conversation_id || conversation)}
      />
      <TaskOrderPicker
        value={order}
        onChange={(order) => update({ order })}
        customerId={customerId}
        numbers={conversation?.order_numbers}
        canReadOrders={user.role !== "staff"}
      />
      <TaskDescriptionEditor
        text={description}
        doc={doc}
        disabled={busy}
        files={attachments}
        add={addFiles}
        onChange={(description, doc) => update({ description, doc })}
      />
      <div className="task-drafts">
        {fileError && (
          <Alert role="alert" color="red">
            {fileError}
          </Alert>
        )}
        {attachments.map((file) => (
          <DraftAttachment
            key={file.id}
            file={file}
            busy={busy}
            remove={() => {
              update({
                attachments: attachments.filter((f) => f.id !== file.id),
              });
              setFileError("");
            }}
          />
        ))}
        <FileButton
          multiple
          onChange={addFiles}
          disabled={busy || attachments.length >= 20}
        >
          {(props) => (
            <Button
              {...props}
              type="button"
              variant="light"
              size="xs"
              disabled={busy || attachments.length >= 20}
            >
              {t("attach")} · {attachments.length}/20
            </Button>
          )}
        </FileButton>
      </div>
      <div className="task-form-grid">
        <Select
          label={t("board")}
          required
          allowDeselect={false}
          data={options(
            boards.data?.filter((b) => !b.archived || b.id === task?.board_id),
          )}
          value={boardId}
          onChange={(v) =>
            update({
              boardId: v || "",
              statusId:
                boards.data?.find((b) => b.id === v)?.statuses[0]?.id || "",
              completion: "",
            })
          }
        />
        <Select
          label={t("status")}
          data={options(board?.statuses)}
          allowDeselect={false}
          value={statusId}
          onChange={(v) => update({ statusId: v || "", completion: "" })}
        />
        <Select
          label={t("type")}
          required
          allowDeselect={false}
          data={options(
            types.data?.filter((k) => k.active || k.id === task?.type_id),
          )}
          value={typeId}
          onChange={(v) => update({ typeId: v || "" })}
        />
        <Select
          label={t("priority")}
          data={["low", "normal", "high", "urgent"].map((value) => ({
            value,
            label: t(value),
          }))}
          value={priority}
          onChange={(v) => update({ priority: v || "normal" })}
        />
        <div>
          <Select
            label={t("assignee")}
            data={memberOptions(team.data)}
            value={assignee}
            onChange={(assignee) => update({ assignee })}
            searchable
            clearable
            placeholder={t("unassigned")}
          />
          {assignee !== user.id && (
            <Button
              size="compact-xs"
              variant="subtle"
              type="button"
              onClick={() => update({ assignee: user.id })}
            >
              {t("assignMe")}
            </Button>
          )}
        </div>
        <TextInput
          type={dateOnly ? "date" : "datetime-local"}
          label={t("due") + " · " + zone}
          value={dateOnly ? due.slice(0, 10) : due}
          onChange={(e) =>
            update({
              due:
                e.target.value && dateOnly
                  ? e.target.value + "T23:59"
                  : e.target.value,
            })
          }
        />
      </div>
      <Checkbox
        label={t("dateOnly")}
        checked={dateOnly}
        onChange={(e) => update({ dateOnly: e.target.checked })}
      />
      <MultiSelect
        label={t("watchers")}
        data={memberOptions(team.data)}
        value={watchers}
        onChange={(watchers) => update({ watchers })}
        searchable
        maxValues={50}
      />
      <TagsInput
        label={t("labels")}
        value={labels}
        onChange={(labels) => update({ labels })}
        maxTags={30}
      />
      {(task?.conversation_id || conversation) && (
        <p className="muted">
          {t("linked")}:{" "}
          {task?.customer_name ||
            conversation?.display_name ||
            conversation?.name ||
            conversation?.phone}
        </p>
      )}
      {task &&
        board?.statuses.find((s) => s.id === statusId)?.terminal &&
        (!wasCompleted || !!completion) && (
          <Textarea
            label={t("completionComment")}
            maxLength={5000}
            value={completion}
            description="Комментарий отправится при нажатии «Сохранить»."
            onChange={(e) => update({ completion: e.target.value })}
          />
        )}
      <div className="task-actions">
        <span className="task-autosave">{status}</span>
        <Button
          type="button"
          variant="default"
          onClick={onCancel}
          disabled={busy}
        >
          {t("close")}
        </Button>
        <Button
          type="submit"
          loading={busy}
          disabled={!title.trim() || !board || !typeId || !statusId}
        >
          {saved && status.startsWith("Сохранено") ? "Готово" : t("save")}
        </Button>
      </div>
    </form>
  );
}

function QuickFields({
  task,
  team,
  board,
  onBusy,
}: {
  task: Detail;
  team?: Member[];
  board?: Board;
  onBusy: (busy: boolean) => void;
}) {
  const { t } = useTranslation("tasks");
  const query = useQueryClient();
  const [error, setError] = useState("");
  const [pending, setPending] = useState<Partial<Task> | null>(null);
  const current = { ...task, ...pending };
  async function change(values: Partial<Task>) {
    if (pending) return;
    setError("");
    setPending(values);
    onBusy(true);
    try {
      const updated = await api<Task>("/api/tasks/" + task.id, "PATCH", {
        version: task.version,
        ...values,
      });
      query.setQueryData<Detail>(
        ["task", task.code],
        (prev) => prev && { ...prev, ...updated },
      );
      void refresh(query);
    } catch (e) {
      setError(errorText(e));
      void query.invalidateQueries({ queryKey: ["task", task.code] });
    } finally {
      setPending(null);
      onBusy(false);
    }
  }
  return (
    <div className="task-quick">
      <Select
        size="xs"
        label={t("status")}
        data={options(board?.statuses)}
        value={current.status_id}
        disabled={!!pending}
        allowDeselect={false}
        onChange={(v) => {
          if (v) void change({ status_id: v });
        }}
      />
      <Select
        size="xs"
        label={t("assignee")}
        data={memberOptions(team)}
        value={current.assignee_id}
        placeholder={t("unassigned")}
        searchable
        clearable
        disabled={!!pending}
        onChange={(assignee_id) => void change({ assignee_id })}
      />
      <MultiSelect
        className="task-quick-watchers"
        size="xs"
        label={t("watchers")}
        data={memberOptions(team)}
        value={current.watchers}
        searchable
        maxValues={50}
        disabled={!!pending}
        onChange={(watchers) => void change({ watchers })}
      />
      {error && (
        <Alert role="alert" color="red">
          {error}
        </Alert>
      )}
    </div>
  );
}

export function TaskDialogs({ user }: { user: User }) {
  const { t } = useTranslation("tasks");
  const query = useQueryClient();
  const [key, setKey] = useState<string | null>(currentTask);
  const [creating, setCreating] = useState(false);
  const [initialStatusId, setInitialStatusId] = useState<string>();
  const [changing, setChanging] = useState(false);
  const [initialBoardId, setInitialBoardId] = useState<string>();
  const [conversation, setConversation] = useState<Conversation>();
  const [customer, setCustomer] = useState<{ id: string; name: string }>();
  const [editing, setEditing] = useState(false);
  const [openedImage, setOpenedImage] = useState<{
    source: "description" | "comment";
    image: DialogImage;
  } | null>(null);
  const previousPath = useRef("/tasks");
  const catalogs = useCatalogs();
  const zone = catalogs.config.data?.timezone || "Asia/Seoul";
  const detail = useQuery({
    queryKey: ["task", key],
    queryFn: () => api<Detail>("/api/tasks/" + key),
    enabled: !!key,
    refetchInterval: editing ? false : 15000,
  });
  useEffect(() => {
    const handler = (event: Event) => {
      const d = (event as CustomEvent<TaskEvent>).detail;
      previousPath.current = location.pathname.startsWith("/tasks/")
        ? "/tasks"
        : location.pathname + location.search;
      setEditing(false);
      setOpenedImage(null);
      setKey(d.key || null);
      setCreating(!d.key);
      setInitialBoardId(d.boardId);
      setInitialStatusId(d.statusId);
      setConversation(d.conversation);
      setCustomer(d.customer);
      if (d.key) history.pushState({}, "", "/tasks/" + d.key);
    };
    const pop = () => {
      setOpenedImage(null);
      setKey(currentTask());
      setCreating(false);
      setEditing(false);
    };
    window.addEventListener("crm:task", handler);
    window.addEventListener("popstate", pop);
    return () => {
      window.removeEventListener("crm:task", handler);
      window.removeEventListener("popstate", pop);
    };
  }, []);
  function close() {
    setOpenedImage(null);
    setKey(null);
    setCreating(false);
    setEditing(false);
    history.replaceState({}, "", previousPath.current);
  }
  function saved(task: Pick<Task, "id" | "version" | "code">) {
    setCreating(false);
    setEditing(false);
    setKey(task.code);
    history.replaceState({}, "", "/tasks/" + task.code);
    refresh(query);
  }
  const task = detail.data;
  const files = orderedFiles(task);
  const photos = files.filter(isImage);
  const inline = new Set(pictureIds(task?.description_doc));
  const otherPhotos = photos.filter((f) => !inline.has(f.id));
  const showValue = (field: string, v: unknown): string => {
    if (v === null || v === undefined || v === "") return "—";
    if (Array.isArray(v)) return v.map((x) => showValue(field, x)).join(", ");
    if (field === "customer_id")
      return v === task?.customer_id
        ? task.customer_name || "Клиент"
        : "Другой клиент";
    if (field === "board_id")
      return catalogs.boards.data?.find((x) => x.id === v)?.name || String(v);
    if (field === "status_id")
      return (
        catalogs.boards.data?.flatMap((x) => x.statuses).find((x) => x.id === v)
          ?.name || String(v)
      );
    if (field === "type_id")
      return catalogs.types.data?.find((x) => x.id === v)?.name || String(v);
    if (["assignee_id", "watchers"].includes(field))
      return catalogs.team.data?.find((x) => x.id === v)?.name || String(v);
    if (field === "priority") return t(String(v));
    if (field === "due_at") return dateText(String(v), zone);
    if (field === "attachment_ids") return t("files");
    return String(v);
  };
  return (
    <>
      <Modal opened={creating} onClose={close} title={t("create")} size="lg">
        <TaskForm
          user={user}
          initialStatusId={initialStatusId}
          initialBoardId={initialBoardId}
          conversation={conversation}
          customer={customer}
          onDone={saved}
          onCancel={close}
        />
      </Modal>
      <Drawer
        opened={!!key}
        closeOnEscape={!openedImage}
        trapFocus={!openedImage}
        onClose={close}
        position="right"
        size="lg"
        title={key || t("details")}
      >
        {detail.isLoading && <Loader />}
        {detail.error && <Alert color="red">{errorText(detail.error)}</Alert>}
        {task &&
          (editing ? (
            <TaskForm
              user={user}
              key={task.id}
              task={task}
              onDone={saved}
              onCancel={() => setEditing(false)}
            />
          ) : (
            <div className="task-detail">
              <div className="task-detail-top">
                <Badge color={task.status.color}>{task.status.name}</Badge>
                <Badge color={task.priority === "urgent" ? "red" : "gray"}>
                  {t(task.priority)}
                </Badge>
                <Button
                  variant="light"
                  disabled={changing}
                  onClick={() => setEditing(true)}
                >
                  {t("edit")}
                </Button>
              </div>
              <h2>
                <NumberLinks text={task.title} />
              </h2>
              {readDraft("crm.task." + user.id + "." + task.id) && (
                <Alert color="orange">
                  Есть несохранённый черновик. Откройте «Изменить», чтобы
                  восстановить его.
                </Alert>
              )}
              <QuickFields
                key={"quick-" + task.id}
                task={task}
                team={catalogs.team.data}
                board={catalogs.boards.data?.find(
                  (b) => b.id === task.board_id,
                )}
                onBusy={setChanging}
              />
              {task.customer_id && (
                <Button
                  variant="light"
                  onClick={() => {
                    close();
                    openCustomer(task.customer_id!);
                  }}
                >
                  {task.customer_name || "Клиент"}
                </Button>
              )}
              <div className="task-description" dir="auto">
                {task.description_doc ? (
                  <TaskDocument
                    doc={task.description_doc}
                    files={photos}
                    open={(image) =>
                      setOpenedImage({ source: "description", image })
                    }
                  />
                ) : (
                  <Markdown skipHtml remarkPlugins={[linkCustomerNumbers]}>
                    {task.description || (photos.length ? "" : "—")}
                  </Markdown>
                )}
                {!!otherPhotos.length && (
                  <div className="tc-files">
                    {otherPhotos.map((file) => (
                      <FileView
                        key={file.id}
                        file={file}
                        open={() =>
                          setOpenedImage({ source: "description", image: file })
                        }
                      />
                    ))}
                  </div>
                )}
                <div className="tc-bar tc-actions">
                  <TaskReactions
                    userId={user.id}
                    emoji={task.comment_emoji}
                    reactions={task.description_reactions || []}
                    path={"/api/tasks/" + task.id}
                    onChange={() => refresh(query)}
                  />
                </div>
              </div>
              {openedImage?.source === "description" && (
                <ImageViewer
                  initialImage={openedImage.image}
                  images={photos}
                  onClose={() => setOpenedImage(null)}
                />
              )}
              <dl className="task-facts">
                {[
                  [t("board"), task.board_name],
                  [t("type"), task.type_name],
                  [t("author"), task.author_name],
                  [t("due"), dateText(task.due_at, zone, task.due_date_only)],
                  [t("createdAt"), dateText(task.created_at, zone)],
                  [t("completedAt"), dateText(task.completed_at, zone)],
                  [t("order"), task.order_no],
                ].map(([label, value]) => (
                  <div key={String(label)}>
                    <dt>{label}</dt>
                    <dd
                      className={
                        label === t("due") && task.overdue ? "task-overdue" : ""
                      }
                    >
                      {value || "—"}
                    </dd>
                  </div>
                ))}
              </dl>
              <div className="task-tags">
                {task.labels.map((label) => (
                  <Badge key={label} variant="light">
                    {label}
                  </Badge>
                ))}
              </div>
              {task.conversation_id && (
                <Button
                  variant="subtle"
                  onClick={() => {
                    const id = task.conversation_id;
                    close();
                    openConversation(id!, task.conversation_medium);
                  }}
                >
                  {t("chat")} · {task.customer_name}
                </Button>
              )}
              <div className="task-file-list">
                {files
                  .filter((file) => !isImage(file))
                  .map((a) => (
                    <a key={a.id} href={a.url} target="_blank" rel="noreferrer">
                      {a.name} · {Math.ceil(a.size / 1024)} КБ
                    </a>
                  ))}
              </div>
              <TaskComments
                key={task.id}
                taskId={task.id}
                userId={user.id}
                team={catalogs.team.data || []}
                openedImage={
                  openedImage?.source === "comment" ? openedImage.image : null
                }
                setOpenedImage={(image) =>
                  setOpenedImage(image ? { source: "comment", image } : null)
                }
                comments={task.comments}
                emoji={task.comment_emoji}
                formatDate={(value) => dateText(value, zone)}
                onChange={() => refresh(query)}
              />
              <details>
                <summary>
                  {t("history")} · {task.history.length}
                </summary>
                {task.history.map((h) => (
                  <article className="task-history" key={h.id}>
                    <small>
                      {dateText(h.created_at, zone)} · {h.user_name}
                    </small>
                    {Object.entries(h.changes).map(([field, values]) =>
                      field === "formatting" ? (
                        <p key={field}>{t("formatting")}</p>
                      ) : (
                        <p key={field}>
                          {t(
                            (
                              {
                                board_id: "board",
                                status_id: "status",
                                type_id: "type",
                                assignee_id: "assignee",
                                due_at: "due",
                                order_no: "order",
                                attachment_ids: "files",
                                conversation_id: "linked",
                              } as Record<string, string>
                            )[field] || field,
                          )}
                          : {showValue(field, values[0])} →{" "}
                          {showValue(field, values[1])}
                        </p>
                      ),
                    )}
                  </article>
                ))}
              </details>
            </div>
          ))}
      </Drawer>
    </>
  );
}

export function ConversationTasks({
  conversation,
}: {
  conversation: Conversation;
}) {
  const { t } = useTranslation("tasks");
  const tasks = useQuery({
    queryKey: ["tasks", "conversation", conversation.id],
    queryFn: () =>
      api<TaskPage>(
        "/api/tasks?conversation_id=" + conversation.id + "&view=open",
      ),
    refetchInterval: 20000,
  });
  return (
    <section className="conversation-tasks">
      <div className="crm-detail-heading">
        <span>
          {t("tasks")}: {tasks.isLoading ? "…" : tasks.data?.total || "нет"}
        </span>
        <Button
          variant="light"
          size="xs"
          leftSection={<Plus size={14} />}
          onClick={() => createTask(conversation)}
        >
          Создать
        </Button>
      </div>
      {tasks.error && <Alert color="red">{errorText(tasks.error)}</Alert>}
      {tasks.data?.items.map((task) => (
        <button
          className="task-link"
          key={task.id}
          onClick={() => openTask(task.code)}
        >
          <b>{task.code}</b> {task.title}
          <small>
            {task.status.name} · {task.assignee_name}
          </small>
        </button>
      ))}
    </section>
  );
}

function OrderMarketNotice({ item, onRead, onOrder, onChat }: {
  item: Notice;
  onRead: () => void;
  onOrder: (order: DialogOrder) => void;
  onChat: (id: string) => void;
}) {
  const [feedback, setFeedback] = useState("");
  const { text, title, copy_body, order_id, order_number, conversation_id } = item.payload;
  async function copy(body: string) {
    try {
      await navigator.clipboard.writeText(body);
      setFeedback("Текст скопирован");
      onRead();
    } catch {
      setFeedback("Выделите текст выше и скопируйте вручную.");
    }
  }
  return <article className={"task-notice order-market-notice" + (item.read_at ? "" : " unread")}>
    <b>{title}</b>
    <p>{text}</p>
    {copy_body && <div className="order-market-copy">
      <b>Текст для клиента</b>
      <p dir="auto">{copy_body}</p>
      <Button size="compact-xs" variant="light" onClick={() => void copy(copy_body)}>Скопировать текст</Button>
      {feedback && <small role="status">{feedback}</small>}
    </div>}
    <div className="task-actions">
      {order_id && <button className="template-link" type="button" onClick={() => {
        onRead();
        onOrder({ order_id, number: order_number || "" });
      }}>Открыть заказ</button>}
      {conversation_id && <a href={"/?conversation=" + encodeURIComponent(conversation_id)} onClick={event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
        event.preventDefault();
        onRead();
        onChat(conversation_id);
      }}>Открыть диалог</a>}
    </div>
    <small>{dateText(item.created_at)}</small>
  </article>;
}

export function NotificationBell() {
  const { t } = useTranslation("tasks");
  const query = useQueryClient();
  const [opened, setOpened] = useState(false);
  const [order, setOrder] = useState<DialogOrder>();
  const [page, setPage] = useState(0);
  const [error, setError] = useState("");
  const notices = useQuery({
    queryKey: ["notifications", page],
    queryFn: () =>
      api<{ unread: number; items: Notice[] }>(
        "/api/notifications?offset=" + page * 50,
      ),
    refetchInterval: 15000,
  });
  async function read(ids?: string[]) {
    try {
      await api(
        ids ? "/api/notifications/read" : "/api/notifications/read-all",
        "POST",
        ids ? { ids } : {},
      );
      void query.invalidateQueries({ queryKey: ["notifications"] });
    } catch (e) {
      setError(errorText(e));
    }
  }
  return (
    <>
      <Button
        variant="subtle"
        leftSection={<Bell size={18} />}
        onClick={() => setOpened(true)}
        aria-label={t("notifications")}
      >
        {(notices.data?.unread || 0) > 99 ? "99+" : notices.data?.unread || 0}
      </Button>
      <Drawer
        position="right"
        opened={opened}
        onClose={() => setOpened(false)}
        title={t("notifications")}
        size="md"
      >
        <p className="muted">{t("inApp")}</p>
        {(error || notices.error) && (
          <Alert color="red">{error || errorText(notices.error)}</Alert>
        )}
        {!!notices.data?.items.length && (
          <Button variant="subtle" size="xs" onClick={() => void read()}>
            Прочитать все
          </Button>
        )}
        {!notices.data?.items.length && <p>{t("noNotifications")}</p>}
        {notices.data?.items.map((n) => n.kind === "order.market" ? (
          <OrderMarketNotice key={n.id} item={n}
            onRead={() => { if (!n.read_at) void read([n.id]); }}
            onOrder={value => { setOpened(false); setOrder(value); }}
            onChat={id => { setOpened(false); openConversation(id); }} />
        ) : (
          <button
            key={n.id}
            className={"task-notice " + (!n.read_at ? "unread" : "")}
            onClick={() => {
              void read([n.id]);
              setOpened(false);
              if (n.payload.conversation_id)
                openConversation(n.payload.conversation_id);
              else if (n.payload.number) openTask("T-" + n.payload.number);
            }}
          >
            <small>{n.payload.text}</small>
            <b>
              {n.payload.number ? "T-" + n.payload.number + " · " : ""}
              {n.payload.title}
            </b>
            <small>{dateText(n.created_at)}</small>
          </button>
        ))}
        <div className="task-actions">
          <Button
            variant="subtle"
            disabled={!page}
            onClick={() => setPage((p) => p - 1)}
          >
            {t("prev")}
          </Button>
          <Button
            variant="subtle"
            disabled={(notices.data?.items.length || 0) < 50}
            onClick={() => setPage((p) => p + 1)}
          >
            {t("next")}
          </Button>
        </div>
      </Drawer>
      {order && <DialogOrderDrawer order={order} backLabel="К уведомлениям"
        onClose={() => { setOrder(undefined); setOpened(true); }} />}
    </>
  );
}

type ReportRow = {
  author_id: string;
  assignee_id: string | null;
  author_name: string;
  assignee_name: string;
  total: number;
  open: number;
  completed: number;
  overdue: number;
  hours: number | null;
};
function AssignmentReport({
  user,
  onDrill,
}: {
  user: User;
  onDrill: (filters: Record<string, string>) => void;
}) {
  const { t } = useTranslation("tasks");
  const { boards, types, config } = useCatalogs();
  const zone = config.data?.timezone || "Asia/Seoul";
  const today = wallTime(new Date().toISOString(), zone).slice(0, 10);
  const [start, setStart] = useState(today.slice(0, 8) + "01");
  const [end, setEnd] = useState(today);
  const [board, setBoard] = useState<string | null>(null);
  const [kind, setKind] = useState<string | null>(null);
  const nextDay = end
    ? new Date(Date.parse(end + "T00:00:00Z") + 86400000)
        .toISOString()
        .slice(0, 10)
    : "";
  const valid = !!start && !!end && end >= start;
  const params = new URLSearchParams(
    valid
      ? {
          start: toIso(start + "T00:00", zone),
          end: toIso(nextDay + "T00:00", zone),
          ...(board ? { board_id: board } : {}),
          ...(kind ? { type_id: kind } : {}),
        }
      : {},
  );
  const report = useQuery({
    queryKey: ["task-report", user.id, params.toString()],
    queryFn: () =>
      api<{ rows: ReportRow[] }>("/api/reports/assignments?" + params),
    enabled: valid,
  });
  return (
    <section className="surface task-report">
      <p>{t("reportHint")}</p>
      <p className="muted">
        {t(user.role === "admin" ? "reportAll" : "reportMine")}
      </p>
      <div className="task-filters">
        <TextInput
          type="date"
          label={t("periodFrom")}
          value={start}
          onChange={(e) => setStart(e.currentTarget.value)}
        />
        <TextInput
          type="date"
          label={t("periodTo")}
          value={end}
          onChange={(e) => setEnd(e.currentTarget.value)}
        />
        <Select
          label={t("board")}
          data={options(boards.data)}
          value={board}
          onChange={setBoard}
          clearable
        />
        <Select
          label={t("type")}
          data={options(types.data)}
          value={kind}
          onChange={setKind}
          clearable
        />
        <Button
          variant="light"
          disabled={!valid}
          component="a"
          href={"/api/reports/assignments?" + params + "&format=csv"}
        >
          {t("export")}
        </Button>
      </div>
      {!valid && <Alert color="orange">{t("dateError")}</Alert>}
      {report.error && <Alert color="red">{errorText(report.error)}</Alert>}
      {report.isLoading && <Loader />}
      <div className="task-table">
        <Table highlightOnHover>
          <Table.Thead>
            <Table.Tr>
              {[
                "filterAuthor",
                "filterAssignee",
                "total",
                "open",
                "completed",
                "overdueCount",
                "hours",
              ].map((k) => (
                <Table.Th key={k}>{t(k)}</Table.Th>
              ))}
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {report.data?.rows.map((r) => (
              <Table.Tr
                key={r.author_id + ":" + r.assignee_id}
                onClick={() =>
                  onDrill({
                    author_id: r.author_id,
                    assignee_id: r.assignee_id || "unassigned",
                    view: "all",
                    created_from: params.get("start")!,
                    created_to: params.get("end")!,
                    ...(board ? { board_id: board } : {}),
                    ...(kind ? { type_id: kind } : {}),
                    ...(user.role !== "admin" ? { related_me: "true" } : {}),
                  })
                }
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter") e.currentTarget.click();
                }}
              >
                <Table.Td>{r.author_name}</Table.Td>
                <Table.Td>{r.assignee_name}</Table.Td>
                <Table.Td>{r.total}</Table.Td>
                <Table.Td>{r.open}</Table.Td>
                <Table.Td>{r.completed}</Table.Td>
                <Table.Td className={r.overdue ? "task-overdue" : ""}>
                  {r.overdue}
                </Table.Td>
                <Table.Td>{r.hours ?? "—"}</Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </div>
      {report.data?.rows.length === 0 && <p>{t("empty")}</p>}
    </section>
  );
}

const taskDragType = "application/x-koravto-task";

type Insertion = { anchor_id: string; placement: "before" | "after" };

// Leave the source node in place throughout the native drag. Only paint a line
// at the destination so the card midpoints remain stable under the pointer.
function insertionAt(
  event: React.DragEvent<HTMLElement>,
  taskId: string,
): Insertion | null {
  const cards = Array.from(
    event.currentTarget.querySelectorAll<HTMLElement>(".task-card[data-task-id]"),
  );
  const source = cards.findIndex((card) => card.dataset.taskId === taskId);
  if (source < 0) return null;
  let gap = cards.findIndex((card) => {
    const rect = card.getBoundingClientRect();
    return event.clientY < rect.top + rect.height / 2;
  });
  if (gap === -1) gap = cards.length;
  if (gap < source)
    return { anchor_id: cards[gap].dataset.taskId!, placement: "before" };
  if (gap > source + 1)
    return { anchor_id: cards[gap - 1].dataset.taskId!, placement: "after" };
  return null;
}

function placedCards(column: Task[], task: Task, insert: Insertion) {
  const other = column.filter((card) => card.id !== task.id);
  const anchor = other.findIndex((card) => card.id === insert.anchor_id);
  if (anchor < 0 || other.length === column.length) return column;
  other.splice(anchor + Number(insert.placement === "after"), 0, task);
  return other;
}

function taskDragImage(event: React.DragEvent<HTMLElement>) {
  const card = event.currentTarget;
  const rect = card.getBoundingClientRect();
  // Snapshot an attached card so the native drag image also works in Firefox.
  const frame = document.createElement("div");
  frame.className = "task-drag-image";
  frame.setAttribute("aria-hidden", "true");
  frame.inert = true;
  frame.style.left = rect.left - 16 + "px";
  frame.style.top = rect.top - 16 + "px";
  const copy = card.cloneNode(true) as HTMLElement;
  copy.style.width = rect.width + "px";
  copy.querySelectorAll("[id]").forEach((el) => el.removeAttribute("id"));
  frame.append(copy);
  document.body.append(frame);
  try {
    event.dataTransfer.setDragImage(
      frame,
      event.clientX - rect.left + 16,
      event.clientY - rect.top + 16,
    );
  } finally {
    requestAnimationFrame(() => frame.remove());
  }
  return rect.height;
}

type BoardAction = {
  kind: "settings" | "addBoard" | "editBoard" | "addColumn" | "editColumn";
  boardId?: string;
  statusId?: string;
};

export function TasksPage({ user }: { user: User }) {
  const { t } = useTranslation("tasks");
  const preferences = useQuery({
    queryKey: ["task-filters", user.id],
    queryFn: () =>
      api<Record<string, string>>(`/api/users/${user.id}/task-filters`),
    staleTime: Infinity,
  });
  if (!preferences.data) {
    if (preferences.error)
      return (
        <Alert color="red">
          {errorText(preferences.error)}{" "}
          <Button onClick={() => void preferences.refetch()}>
            {t("refresh")}
          </Button>
        </Alert>
      );
    return <Loader />;
  }
  return <TaskViews key={user.id} user={user} filters={preferences.data} />;
}

function TaskViews({
  user,
  filters,
}: {
  user: User;
  filters: Record<string, string>;
}) {
  const { t } = useTranslation("tasks");
  const query = useQueryClient();
  const { boards, types, team, config } = useCatalogs();
  const saved = useReloadPosition(
    user.id, "tasks", (): { mode: string; page: number } => ({ mode, page }),
  );
  const [mode, setMode] = useState(saved?.mode ?? "kanban");
  const filterKey = ["task-filters", user.id];
  const save = useMutation({
    scope: { id: "task-filters-" + user.id },
    mutationFn: async (next: Record<string, string>) => {
      // Skip superseded edits that were queued while a save was in flight.
      if (query.getQueryData(filterKey) === next)
        await api(`/api/users/${user.id}/task-filters`, "PUT", next);
    },
  });
  function setFilters(next: Record<string, string>) {
    const active = Object.fromEntries(
      Object.entries(next).filter(([, value]) => value),
    );
    const snapshot = query.setQueryData<Record<string, string>>(filterKey, {
      ...active,
      view: active.view || "all",
    });
    if (snapshot) save.mutate(snapshot);
  }
  const [page, setPage] = useState(saved?.page ?? 0);
  const [search] = useDebouncedValue(filters.q || "", 300);
  const [error, setError] = useState("");
  const [settings, setSettings] = useState<BoardAction | null>(null);
  const [drag, setDrag] = useState<{ task: Task; height: number } | null>(null);
  const [drop, setDrop] = useState<{
    status: string;
    insert: Insertion | null;
  } | null>(null);
  const [moving, setMoving] = useState<{
    task: Task;
    status: string;
    insert?: Insertion;
  } | null>(null);
  const busy = !!moving;
  const board = filters.board_id || "";
  const kanban = mode === "kanban";
  const sort = kanban ? filters.kanban_sort || "manual" : filters.sort || "updated";
  const manual = sort === "manual";
  const params = new URLSearchParams({
    ...Object.fromEntries(
      Object.entries({ ...filters, q: search }).filter(
        ([key, value]) => key !== "kanban_sort" && value,
      ),
    ),
    sort,
    offset: String(page * 100),
  });
  const tasks = useQuery({
    queryKey: ["tasks", user.id, params.toString()],
    queryFn: () => api<TaskPage>("/api/tasks?" + params),
    refetchInterval: 15000,
    enabled: mode !== "report",
  });
  const change = (key: string, value: string | null) => {
    setFilters({
      ...query.getQueryData<Record<string, string>>(filterKey),
      [key]: value || "",
      ...(key === "board_id" ? { status_id: "" } : {}),
    });
    setPage(0);
  };
  async function move(task: Task, status: string, insert?: Insertion) {
    if (busy || (task.status_id === status && !insert)) return;
    setError("");
    setMoving({ task, status, insert });
    try {
      if (insert) {
        await api("/api/tasks/" + task.id + "/reorder", "POST", {
          board_id: task.board_id,
          status_id: task.status_id,
          ...insert,
        });
        await query.invalidateQueries({ queryKey: ["tasks"] });
      } else {
        await api("/api/tasks/" + task.id, "PATCH", {
          version: task.version,
          status_id: status,
        });
        await refresh(query);
      }
    } catch (e) {
      setError(errorText(e));
      void query.invalidateQueries({ queryKey: ["tasks"] });
    } finally {
      setMoving(null);
    }
  }
  const selectedBoard = boards.data?.find((b) => b.id === board);
  const visibleBoards = selectedBoard
    ? [selectedBoard]
    : boards.data?.filter(
        (b) =>
          !b.archived ||
          tasks.data?.items.some((task) => task.board_id === b.id),
      ) || [];
  const zone = config.data?.timezone || "Asia/Seoul";
  return (
    <div className="tasks-page">
      <div className="task-toolbar">
        <div className="task-tabs">
          {["kanban", "list", "report"].map((m) => (
            <Button
              key={m}
              variant={mode === m ? "filled" : "default"}
              onClick={() => {
                setMode(m);
                setPage(0);
              }}
            >
              {t(m)}
            </Button>
          ))}
          <Button
            variant="light"
            onClick={() => {
              setMode("list");
              setFilters({ view: "mine" });
              setPage(0);
            }}
          >
            {t("myOpenTasks")}
          </Button>
        </div>
        <div className="task-actions">
          {user.role === "admin" && (
            <Button
              variant="default"
              leftSection={<Settings2 size={16} />}
              onClick={() => setSettings({ kind: "settings", boardId: board })}
            >
              {t("settings")}
            </Button>
          )}
          <Button
            leftSection={<Plus size={16} />}
            onClick={() =>
              createTask(
                undefined,
                undefined,
                selectedBoard && !selectedBoard.archived
                  ? selectedBoard.id
                  : undefined,
              )
            }
          >
            {t("create")}
          </Button>
        </div>
      </div>
      {mode === "report" ? (
        <AssignmentReport
          user={user}
          onDrill={(f) => {
            setFilters(f);
            setMode("list");
            setPage(0);
          }}
        />
      ) : (
        <>
          <div className="task-filters surface">
            <TextInput
              className="task-search"
              placeholder={t("search")}
              value={filters.q || ""}
              maxLength={200}
              onChange={(e) => change("q", e.currentTarget.value)}
              aria-label={t("search")}
            />
            <Select
              aria-label={t("board")}
              placeholder={t("board")}
              data={[
                { value: "all", label: t("all") },
                ...options(boards.data),
              ]}
              value={board || "all"}
              onChange={(v) => change("board_id", v === "all" ? null : v)}
            />
            <Select
              aria-label={t("status")}
              placeholder={t("status")}
              data={options(
                boards.data
                  ?.filter(
                    (b) => !filters.board_id || b.id === filters.board_id,
                  )
                  .flatMap((b) => b.statuses),
              )}
              value={filters.status_id || null}
              onChange={(v) => change("status_id", v)}
              clearable
            />
            <Select
              aria-label={t("all")}
              data={["open", "all", "mine", "created", "overdue"].map(
                (value) => ({ value, label: t(value) }),
              )}
              value={filters.view || "all"}
              onChange={(v) => change("view", v)}
            />
            <Select
              aria-label={t("type")}
              placeholder={t("type")}
              data={options(types.data)}
              value={filters.type_id || null}
              onChange={(v) => change("type_id", v)}
              clearable
            />
            <Select
              aria-label={t("author")}
              placeholder={t("author")}
              data={memberOptions(team.data)}
              value={filters.author_id || null}
              onChange={(v) => change("author_id", v)}
              clearable
              searchable
            />
            <Select
              aria-label={t("assignee")}
              placeholder={t("assignee")}
              data={[
                { value: "unassigned", label: t("unassigned") },
                ...memberOptions(team.data),
              ]}
              value={filters.assignee_id || null}
              onChange={(v) => change("assignee_id", v)}
              clearable
              searchable
            />
            <TextInput
              placeholder={t("labelFilter")}
              aria-label={t("labelFilter")}
              value={filters.label || ""}
              maxLength={200}
              onChange={(e) => change("label", e.currentTarget.value)}
            />
            <Select
              aria-label={t("sort")}
              data={[
                ...(kanban ? ["manual"] : []),
                "updated", "due", "created", "number",
              ].map((value) => ({ value, label: t(value) }))}
              value={sort}
              onChange={(v) => change(kanban ? "kanban_sort" : "sort", v)}
            />
            <Button
              variant="subtle"
              onClick={() => {
                setFilters({ view: "all" });
                setPage(0);
              }}
            >
              {t("reset")}
            </Button>
            <Button
              variant="light"
              component="a"
              href={"/api/tasks/export?" + params}
            >
              {t("export")}
            </Button>
          </div>
          {kanban && !manual && <p className="muted">{t("manualHint")}</p>}
          {save.error && (
            <Alert color="red">
              {errorText(save.error)}{" "}
              <Button onClick={() => setFilters(filters)}>{t("save")}</Button>
            </Alert>
          )}
          {(error || tasks.error || boards.error) && (
            <Alert color="red">
              {error || errorText(tasks.error || boards.error)}
            </Alert>
          )}
          {mode === "kanban" && user.role === "admin" && (
            <div className="task-board-actions">
              <Button
                variant="light"
                leftSection={<Plus size={16} />}
                onClick={() => setSettings({ kind: "addBoard" })}
              >
                {t("addBoard")}
              </Button>
              {selectedBoard && (
                <Button
                  variant="default"
                  leftSection={<Pencil size={14} />}
                  onClick={() =>
                    setSettings({ kind: "editBoard", boardId: board })
                  }
                >
                  {t("editBoard")}
                </Button>
              )}
            </div>
          )}
          {tasks.isLoading && <Loader />}
          {mode === "kanban" ? (
            visibleBoards.map((kanbanBoard) => (
              <section key={kanbanBoard.id} aria-label={kanbanBoard.name}>
                {!selectedBoard && (
                  <h3 className="task-board-heading">{kanbanBoard.name}</h3>
                )}
                <div className="task-kanban" aria-busy={busy}>
                  {kanbanBoard.statuses.map((status) => {
                    const target =
                      drag &&
                      drag.task.board_id === kanbanBoard.id &&
                      drop?.status === status.id &&
                      status.id !== drag.task.status_id;
                    const arrival = target
                      ? drag.task
                      : moving?.task.board_id === kanbanBoard.id &&
                          moving.status === status.id
                        ? moving.task
                        : null;
                    const items = (tasks.data?.items || []).filter(
                      (task) => task.board_id === kanbanBoard.id,
                    );
                    const column = items.filter(
                      (x) =>
                        (x.id === moving?.task.id
                          ? moving.status
                          : x.status_id) === status.id,
                    );
                    const reorderable = manual && !kanbanBoard.archived;
                    let cards = column;
                    if (arrival && moving?.insert) {
                      cards = placedCards(column, arrival, moving.insert);
                    } else if (arrival) {
                      // Entering another column assigns a new rank and timestamp.
                      cards = manual || sort === "updated"
                        ? [arrival, ...column.filter((x) => x.id !== arrival.id)]
                        : items.filter(
                            (x) => x.id === arrival.id || x.status_id === status.id,
                          );
                    }
                    const marker = drop?.status === status.id ? drop.insert : null;
                    return (
                      <section
                        className={
                          "task-column" + (target ? " is-drop-target" : "")
                        }
                        key={status.id}
                        onDragOver={(e) => {
                          if (
                            !drag ||
                            busy ||
                            drag.task.board_id !== kanbanBoard.id ||
                            (drag.task.status_id === status.id && !reorderable)
                          )
                            return;
                          e.preventDefault();
                          e.dataTransfer.dropEffect = "move";
                          const insert = drag.task.status_id === status.id
                            ? insertionAt(e, drag.task.id)
                            : null;
                          setDrop((old) =>
                            old?.status === status.id &&
                            old.insert?.anchor_id === insert?.anchor_id &&
                            old.insert?.placement === insert?.placement
                              ? old
                              : { status: status.id, insert },
                          );
                        }}
                        onDragLeave={(e) => {
                          if (
                            e.relatedTarget instanceof Node &&
                            e.currentTarget.contains(e.relatedTarget)
                          )
                            return;
                          setDrop((current) =>
                            current?.status === status.id ? null : current,
                          );
                        }}
                        onDrop={(e) => {
                          if (
                            !drag ||
                            drag.task.board_id !== kanbanBoard.id ||
                            e.dataTransfer.getData(taskDragType) !==
                              drag.task.id
                          )
                            return;
                          e.preventDefault();
                          setDrag(null);
                          setDrop(null);
                          if (drag.task.status_id === status.id) {
                            const insert = reorderable && insertionAt(e, drag.task.id);
                            if (insert) void move(drag.task, status.id, insert);
                          } else {
                            void move(drag.task, status.id);
                          }
                        }}
                      >
                        <h3>
                          <i style={{ background: status.color }} />
                          {status.name}
                          <span>{column.length}</span>
                          {user.role === "admin" && (
                            <ActionIcon
                              variant="subtle"
                              color="gray"
                              size="sm"
                              aria-label={t("editColumn") + " · " + status.name}
                              title={t("editColumn")}
                              onClick={() =>
                                setSettings({
                                  kind: "editColumn",
                                  boardId: kanbanBoard.id,
                                  statusId: status.id,
                                })
                              }
                            >
                              <Pencil size={14} />
                            </ActionIcon>
                          )}
                        </h3>
                        {cards.map((task, index) =>
                          target && task.id === drag.task.id ? (
                            <div
                              className="task-drop-slot"
                              key={task.id}
                              aria-hidden="true"
                              style={{ height: drag.height }}
                            />
                          ) : (
                            <article
                              key={task.id}
                              data-task-id={task.id}
                              className={
                                "task-card" +
                                (marker?.anchor_id === task.id
                                  ? " insert-" + marker.placement
                                  : "") +
                                (task.overdue ? " overdue" : "") +
                                (drag?.task.id === task.id
                                  ? " is-dragging"
                                  : "") +
                                (moving?.task.id === task.id
                                  ? " is-landing"
                                  : "")
                              }
                              draggable={!busy}
                              onDragStart={(e) => {
                                if (busy) {
                                  e.preventDefault();
                                  return;
                                }
                                e.dataTransfer.effectAllowed = "move";
                                e.dataTransfer.setData(taskDragType, task.id);
                                setDrop(null);
                                setDrag({ task, height: taskDragImage(e) });
                              }}
                              onDragEnd={() => {
                                setDrag(null);
                                setDrop(null);
                              }}
                            >
                              {reorderable && cards.length > 1 ? (
                                <div className="task-rank-actions">
                                  {([-1, 1] as const).map((step) => {
                                    const neighbor = cards[index + step];
                                    const label = t(step < 0 ? "moveUp" : "moveDown");
                                    const Icon = step < 0 ? ChevronUp : ChevronDown;
                                    return (
                                      <button
                                        type="button"
                                        key={step}
                                        disabled={busy || !neighbor}
                                        aria-label={label + " · " + task.code}
                                        title={label}
                                        onClick={() =>
                                          void move(task, status.id, {
                                            anchor_id: neighbor.id,
                                            placement: step < 0 ? "before" : "after",
                                          })
                                        }
                                      >
                                        <Icon size={16} aria-hidden="true" />
                                      </button>
                                    );
                                  })}
                                </div>
                              ) : (
                                <GripVertical
                                  className="task-grip"
                                  size={16}
                                  aria-hidden="true"
                                />
                              )}
                              <button onClick={() => openTask(task.code)}>
                                <small>
                                  {task.code} · {task.type_name}
                                </small>
                                <strong>{task.title}</strong>
                                {task.customer_name && (
                                  <span>↗ {task.customer_name}</span>
                                )}
                                <span className="task-card-meta">
                                  {task.assignee_name}
                                  {task.due_at && (
                                    <span
                                      className={
                                        task.overdue ? "task-overdue" : ""
                                      }
                                    >
                                      {dateText(
                                        task.due_at,
                                        zone,
                                        task.due_date_only,
                                      )}
                                    </span>
                                  )}
                                </span>
                              </button>
                            </article>
                          ),
                        )}
                        {!kanbanBoard.archived && (
                          <button
                            className="task-add"
                            type="button"
                            title={t("create") + " · " + status.name}
                            aria-label={t("create") + " · " + status.name}
                            onClick={() =>
                              createTask(
                                undefined,
                                undefined,
                                kanbanBoard.id,
                                status.id,
                              )
                            }
                          >
                            <Plus size={18} />
                          </button>
                        )}
                      </section>
                    );
                  })}
                  {selectedBoard && user.role === "admin" && (
                    <Button
                      variant="light"
                      leftSection={<Plus size={16} />}
                      onClick={() =>
                        setSettings({ kind: "addColumn", boardId: board })
                      }
                    >
                      {t("addColumn")}
                    </Button>
                  )}
                </div>
              </section>
            ))
          ) : (
            <div className="surface task-table">
              <Table highlightOnHover>
                <Table.Thead>
                  <Table.Tr>
                    {[
                      "number",
                      "title",
                      "status",
                      "assignee",
                      "due",
                      "customer",
                    ].map((k) => (
                      <Table.Th key={k}>{t(k)}</Table.Th>
                    ))}
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {tasks.data?.items.map((task) => (
                    <Table.Tr
                      key={task.id}
                      onClick={() => openTask(task.code)}
                      tabIndex={0}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") openTask(task.code);
                      }}
                    >
                      <Table.Td>{task.code}</Table.Td>
                      <Table.Td>
                        <b>{task.title}</b>
                        <small>
                          {task.board_name} · {task.type_name}
                        </small>
                      </Table.Td>
                      <Table.Td>
                        <Badge color={task.status.color}>
                          {task.status.name}
                        </Badge>
                      </Table.Td>
                      <Table.Td>{task.assignee_name}</Table.Td>
                      <Table.Td className={task.overdue ? "task-overdue" : ""}>
                        {dateText(task.due_at, zone, task.due_date_only)}
                      </Table.Td>
                      <Table.Td>{task.customer_name || "—"}</Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </div>
          )}
          {tasks.data?.total === 0 && (
            <div className="task-empty">{t("empty")}</div>
          )}
          <div className="task-footer">
            <small>
              {t("total")}: {tasks.data?.total || 0}
              {(tasks.data?.total || 0) > 100 && " · " + t("listLimit")}
            </small>
            <div className="task-actions">
              <Button
                variant="default"
                disabled={!page}
                onClick={() => setPage((p) => p - 1)}
              >
                {t("prev")}
              </Button>
              <span>
                {t("page")} {page + 1}
              </span>
              <Button
                variant="default"
                disabled={(page + 1) * 100 >= (tasks.data?.total || 0)}
                onClick={() => setPage((p) => p + 1)}
              >
                {t("next")}
              </Button>
            </div>
          </div>
        </>
      )}
      <Modal
        opened={!!settings}
        onClose={() => setSettings(null)}
        title={settings && t(settings.kind)}
        size="xl"
      >
        {settings && (
          <BoardSettings
            action={settings}
            onSaved={(updated) => {
              if (updated) change("board_id", updated.id);
              setSettings(null);
            }}
          />
        )}
      </Modal>
    </div>
  );
}

function BoardSettings({
  action,
  onSaved,
}: {
  action: BoardAction;
  onSaved: (board?: Board) => void;
}) {
  const { t } = useTranslation("tasks");
  const query = useQueryClient();
  const { boards, types } = useCatalogs();
  const [boardId, setBoardId] = useState<string | null>(action.boardId || null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const board =
    boards.data?.find((b) => b.id === boardId) ||
    (!boardId ? boards.data?.[0] : undefined);
  const full = action.kind === "settings";
  async function run(path: string, method: string, body?: unknown) {
    setBusy(true);
    setError("");
    try {
      const result = await api<Board>(path, method, body);
      for (const key of ["boards", "task-types"])
        await query.invalidateQueries({ queryKey: [key] });
      await refresh(query);
      if (path === "/api/boards" && method === "POST") onSaved(result);
      else if (!full) onSaved();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="task-form">
      {full && <p className="muted">{t("tasksSettingsHint")}</p>}
      {error && <Alert color="red">{error}</Alert>}
      {full && (
        <Select
          label={t("board")}
          data={options(boards.data)}
          value={board?.id || null}
          onChange={setBoardId}
        />
      )}
      {board && (full || action.kind === "editBoard") && (
        <BoardEditor
          key={board.id + board.name + board.archived + board.position}
          board={board}
          busy={busy}
          run={run}
        />
      )}
      {board?.statuses
        .filter(
          (status) =>
            full ||
            (action.kind === "editColumn" && status.id === action.statusId),
        )
        .map((status) => (
          <StatusEditor
            key={
              status.id +
              status.name +
              status.position +
              status.color +
              status.terminal
            }
            status={status}
            board={board}
            busy={busy}
            run={run}
          />
        ))}
      {board && (full || action.kind === "addColumn") && (
        <StatusEditor
          key={board.id + "new" + board.statuses.length}
          board={board}
          busy={busy}
          run={run}
        />
      )}
      {(full || action.kind === "addBoard") && (
        <BoardEditor
          busy={busy}
          run={run}
          nextPosition={boards.data?.length || 0}
        />
      )}
      {full && (
        <>
          <h3>{t("types")}</h3>
          {types.data?.map((kind) => (
            <TypeEditor
              key={kind.id + kind.name + kind.active}
              kind={kind}
              busy={busy}
              run={run}
            />
          ))}
          <TypeEditor key={"new" + types.data?.length} busy={busy} run={run} />
        </>
      )}
    </div>
  );
}
type Runner = (path: string, method: string, body?: unknown) => Promise<void>;
function BoardEditor({
  board,
  nextPosition = 0,
  busy,
  run,
}: {
  board?: Board;
  nextPosition?: number;
  busy: boolean;
  run: Runner;
}) {
  const { t } = useTranslation("tasks");
  const [name, setName] = useState(board?.name || "");
  const [position, setPosition] = useState<number | string>(
    board?.position ?? nextPosition,
  );
  const [archived, setArchived] = useState(board?.archived || false);
  return (
    <div className="task-settings-row">
      <TextInput
        label={t("boardName")}
        maxLength={80}
        value={name}
        onChange={(e) => setName(e.currentTarget.value)}
      />
      <NumberInput
        label={t("position")}
        value={position}
        min={0}
        onChange={setPosition}
      />
      {board && (
        <Checkbox
          label={t("archived")}
          checked={archived}
          onChange={(e) => setArchived(e.currentTarget.checked)}
        />
      )}
      <Button
        disabled={busy || !name.trim()}
        onClick={() =>
          void run(
            board ? "/api/boards/" + board.id : "/api/boards",
            board ? "PUT" : "POST",
            {
              name,
              position: Number(position),
              archived,
            },
          )
        }
      >
        {t(board ? "save" : "addBoard")}
      </Button>
    </div>
  );
}
function StatusEditor({
  board,
  status,
  busy,
  run,
}: {
  board: Board;
  status?: Status;
  busy: boolean;
  run: Runner;
}) {
  const { t } = useTranslation("tasks");
  const [name, setName] = useState(status?.name || "");
  const [color, setColor] = useState(status?.color || "blue");
  const [terminal, setTerminal] = useState(status?.terminal || false);
  const [position, setPosition] = useState<number | string>(
    status?.position ?? board.statuses.length,
  );
  const [removing, setRemoving] = useState(false);
  const [moveTo, setMoveTo] = useState<string | null>(null);
  const path = "/api/boards/" + board.id + "/statuses";
  return (
    <div className="task-status-editor">
      <div className="task-settings-row">
        <TextInput
          label={t("statusName")}
          maxLength={80}
          value={name}
          onChange={(e) => setName(e.currentTarget.value)}
        />
        <Select
          label={t("color")}
          data={["blue", "green", "orange", "red", "gray", "violet", "teal"]}
          value={color}
          onChange={(v) => setColor(v || "blue")}
        />
        <NumberInput
          label={t("position")}
          value={position}
          min={0}
          onChange={setPosition}
        />
        <Checkbox
          label={t("terminal")}
          checked={terminal}
          onChange={(e) => setTerminal(e.currentTarget.checked)}
        />
        <Button
          disabled={busy || !name.trim()}
          onClick={() =>
            void run(
              path + (status ? "/" + status.id : ""),
              status ? "PUT" : "POST",
              { name, color, terminal, position: Number(position) },
            )
          }
        >
          {t(status ? "save" : "addStatus")}
        </Button>
        {status && (
          <Button
            variant="subtle"
            color="red"
            disabled={busy || board.statuses.length < 2}
            onClick={() => setRemoving(!removing)}
          >
            {t("remove")}
          </Button>
        )}
      </div>
      {removing && (
        <Alert color="orange">
          <p>{t("removeHint")}</p>
          <Select
            label={t("moveTo")}
            data={options(board.statuses.filter((s) => s.id !== status?.id))}
            value={moveTo}
            onChange={setMoveTo}
          />
          <Button
            mt="sm"
            color="red"
            disabled={busy || !moveTo}
            onClick={() =>
              void run(path + "/" + status?.id + "?move_to=" + moveTo, "DELETE")
            }
          >
            {t("confirm")}
          </Button>
        </Alert>
      )}
    </div>
  );
}
function TypeEditor({
  kind,
  busy,
  run,
}: {
  kind?: Kind;
  busy: boolean;
  run: Runner;
}) {
  const { t } = useTranslation("tasks");
  const [name, setName] = useState(kind?.name || "");
  const [active, setActive] = useState(kind?.active ?? true);
  return (
    <div className="task-settings-row">
      <TextInput
        label={t("name")}
        value={name}
        onChange={(e) => setName(e.currentTarget.value)}
      />
      <Checkbox
        label={t("active")}
        checked={active}
        onChange={(e) => setActive(e.currentTarget.checked)}
      />
      <Button
        disabled={busy || !name.trim()}
        onClick={() =>
          void run(
            "/api/task-types" + (kind ? "?type_id=" + kind.id : ""),
            "POST",
            { name, active, position: kind?.position || 0 },
          )
        }
      >
        {t(kind ? "save" : "addType")}
      </Button>
    </div>
  );
}
