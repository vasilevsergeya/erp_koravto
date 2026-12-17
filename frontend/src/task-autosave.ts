import { del, get, set } from "idb-keyval";
import { useEffect, useRef, useState } from "react";
import { api, uploadFile } from "./api";
import type { DraftTaskFile } from "./TaskFiles";
import { resolvePictures, type DocumentTree } from "./TaskDescription";

export type Fields = {
  title: string;
  description: string;
  doc?: DocumentTree | null;
  boardId: string;
  statusId: string;
  typeId: string;
  priority: string;
  assignee: string | null;
  due: string;
  dateOnly: boolean;
  customerId: string | null;
  conversationId: string | null;
  order: string;
  labels: string[];
  watchers: string[];
  attachments: DraftTaskFile[];
  completion: string;
};
type Saved = { id: string; version: number; code: string };
type Draft = {
  fields: Fields;
  clientId: string;
  revision: string;
  saved?: Saved;
  uploaded: Record<string, string>;
};
const fileKey = (key: string, id: string) => key + ":file:" + id;
export function readDraft(key: string): Draft | null {
  try {
    return JSON.parse(localStorage.getItem(key) || "null");
  } catch {
    return null;
  }
}

export function useTaskAutosave(
  key: string,
  initial: Fields,
  task: Saved | undefined,
  dueTime: (fields: Fields) => string | null,
  refresh: () => void,
  done: (saved: Saved) => void,
) {
  const [restored] = useState(() => readDraft(key));
  const [fields, setFields] = useState(restored?.fields ?? initial);
  const [loading, setLoading] = useState(!!restored);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [warning, setWarning] = useState("");
  const [status, setStatus] = useState("");
  const [saved, setSaved] = useState<Saved | undefined>(
    restored?.saved ?? task,
  );
  const [draft] = useState<Draft>(
    () =>
      restored || {
        fields: initial,
        clientId: crypto.randomUUID(),
        revision: "",
        uploaded: {},
        saved: task && { id: task.id, version: task.version, code: task.code },
      },
  );
  const timer = useRef<number>();
  const pending = useRef<Promise<void>>();
  const dirty = useRef(!!restored);
  const mounted = useRef(true);
  const ready = useRef(!restored);
  const warn = () =>
    setWarning(
      "Браузер не смог записать резервную копию. Дождитесь сохранения на сервере.",
    );

  // File bytes live in IndexedDB. Synchronous metadata includes the last keystroke,
  // the server version and the same creation UUID across refreshes and retries.
  function remember() {
    try {
      localStorage.setItem(
        key,
        JSON.stringify(draft, (k, value) =>
          k === "local" || k === "url" ? undefined : value,
        ),
      );
    } catch {
      warn();
    }
  }
  function forget() {
    try {
      if (readDraft(key)?.revision === draft.revision)
        localStorage.removeItem(key);
    } catch {
      warn();
    }
    for (const file of draft.fields.attachments) {
      if (file.local) void del(fileKey(key, file.id)).catch(warn);
    }
  }
  function update(patch: Partial<Fields>) {
    if (patch.attachments) {
      const ids = new Set(patch.attachments.map((f) => f.id));
      for (const old of draft.fields.attachments)
        if (old.local && !ids.has(old.id))
          void del(fileKey(key, old.id)).catch(warn);
      for (const f of patch.attachments)
        if (f.local && !draft.fields.attachments.some((old) => old.id === f.id))
          void set(fileKey(key, f.id), f.local).catch(warn);
    }
    draft.fields = { ...draft.fields, ...patch };
    draft.revision = crypto.randomUUID();
    setFields(draft.fields);
    dirty.current = true;
    setError("");
    remember();
    window.clearTimeout(timer.current);
    const valid =
      draft.fields.title.trim() && draft.fields.boardId && draft.fields.typeId;
    setStatus(valid ? "Сохранение…" : "Черновик в этом браузере");
    if (valid)
      timer.current = window.setTimeout(
        () => void save(),
        draft.saved ? 650 : 1200,
      );
  }

  async function send(finish: boolean) {
    const f = draft.fields;
    const revision = draft.revision;
    const due = dueTime(f);
    if (f.description.length > 20000)
      throw Error("В описании допустимо до 20 000 символов");
    const ids = new Map<string, string>();
    for (const file of f.attachments) {
      if (file.local && !draft.uploaded[file.id]) {
        const response = await uploadFile(file.local, "/api/task-uploads");
        draft.uploaded[file.id] = response.id;
        if (readDraft(key)?.revision === draft.revision) remember();
      }
      if (!file.local && !file.url && !draft.uploaded[file.id])
        throw Error(
          "Заново прикрепите файл «" + file.name + "» или удалите его.",
        );
      ids.set(file.id, draft.uploaded[file.id] || file.id);
    }
    // A user can remove a file or keep typing during uploads.
    if (revision !== draft.revision) return;
    const target = draft.saved;
    const result = await api<Saved>(
      target ? "/api/tasks/" + target.id : "/api/tasks",
      target ? "PATCH" : "POST",
      {
        title: f.title,
        description: f.description,
        description_doc: f.doc ? resolvePictures(f.doc, ids) : null,
        board_id: f.boardId,
        status_id: f.statusId,
        type_id: f.typeId,
        priority: f.priority,
        assignee_id: f.assignee,
        due_at: due,
        due_date_only: f.dateOnly,
        conversation_id: f.conversationId,
        customer_id: f.customerId,
        order_no: f.order,
        labels: f.labels,
        watchers: f.watchers,
        attachment_ids: Array.from(ids.values()),
        ...(target
          ? {
              version: target.version,
              completion_comment: finish ? f.completion : "",
            }
          : { client_id: draft.clientId }),
      },
    );
    draft.saved = { id: result.id, version: result.version, code: result.code };
    setSaved(draft.saved);
    if (revision === draft.revision && f.completion.trim() && !finish) {
      // Never publish an unfinished comment when pausing between words.
      remember();
      setStatus("Задача сохранена · комментарий в черновике");
    } else if (revision === draft.revision) {
      dirty.current = false;
      forget();
      setStatus("Сохранено · " + result.code);
    } else if (readDraft(key)?.revision === draft.revision) remember();
    refresh();
  }

  async function save(finish = false) {
    window.clearTimeout(timer.current);
    if (!ready.current || !draft.fields.title.trim()) return;
    if (finish) setBusy(true);
    try {
      if (pending.current) await pending.current;
      if (dirty.current && !pending.current && draft.fields.title.trim()) {
        setError("");
        setStatus("Сохранение…");
        pending.current = send(finish).finally(() => {
          pending.current = undefined;
        });
        await pending.current;
      }
      if (finish && mounted.current && draft.saved && !dirty.current)
        done(draft.saved);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setStatus("Не сохранено на сервере");
    } finally {
      if (finish) setBusy(false);
    }
  }
  useEffect(() => {
    mounted.current = true;
    let cancelled = false;
    if (restored) {
      Promise.all(
        restored.fields.attachments.map(async (f) => {
          const existing = initial.attachments.find(
            (item) => item.id === (draft.uploaded[f.id] || f.id),
          );
          if (existing) return { ...existing, id: f.id };
          const local = await get<File>(fileKey(key, f.id)).catch(
            () => undefined,
          );
          return { ...f, local };
        }),
      ).then((attachments) => {
        if (cancelled) return;
        draft.fields = { ...restored.fields, attachments };
        setFields(draft.fields);
        setLoading(false);
        ready.current = true;
        setStatus("Черновик восстановлен");
        if (draft.saved && task && draft.saved.version !== task.version)
          setError(
            "Задача изменилась. Скопируйте нужные правки перед загрузкой новой версии.",
          );
        else if (draft.fields.title.trim()) void save();
      });
    }
    const flush = () => {
      if (dirty.current) void save();
    };
    const hidden = () => {
      if (document.visibilityState === "hidden") flush();
    };
    window.addEventListener("pagehide", flush);
    window.addEventListener("online", flush);
    document.addEventListener("visibilitychange", hidden);
    return () => {
      cancelled = true;
      mounted.current = false;
      window.removeEventListener("pagehide", flush);
      window.removeEventListener("online", flush);
      document.removeEventListener("visibilitychange", hidden);
      window.clearTimeout(timer.current);
      flush();
    };
  }, []);
  return {
    fields,
    update,
    loading,
    busy,
    error,
    status,
    saved,
    warning,
    finish: () => void save(true),
    discard: () => {
      dirty.current = false;
      window.clearTimeout(timer.current);
      forget();
    },
  };
}
