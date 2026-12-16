import { useRef, useState } from "react";
import { ActionIcon, Alert, Button, MultiSelect, Popover, Textarea } from "@mantine/core";
import {
  ArrowDownWideNarrow, AtSign, Download, FileText, Paperclip, Pencil,
  Reply, SmilePlus, Trash2, X,
} from "lucide-react";
import { api, uploadFile } from "./api";
import { ImageViewer, type DialogImage } from "./ImageViewer";
import { memberOptions, type Member } from "./team";
import { taskLabel as t } from "./task-i18n";
import "./task-comments.css";

type Attachment = DialogImage & { size: number; mime: string };
type Reaction = { emoji: string; user_id: string; name: string };
export type TaskComment = {
  id: string;
  parent_id: string | null;
  author_id: string;
  author_name: string;
  created_at: string;
  edited_at: string | null;
  deleted: boolean;
  version: number;
  text: string;
  mentions: string[];
  attachments: Attachment[];
  reactions: Reaction[];
};
type Thread = { item: TaskComment; replies: Thread[]; activity: number };
type Order = "oldest" | "newest" | "recentActivity";
type Props = {
  taskId: string;
  userId: string;
  team: Member[];
  comments: TaskComment[];
  emoji: string[];
  formatDate: (value: string) => string;
  onChange: () => void;
};

// The API returns chronological order. Keep replies in reading order within each thread.
function threads(comments: TaskComment[], order: Order) {
  const index = new Map<string, Thread>();
  const roots: Thread[] = [];
  for (const [i, item] of comments.entries()) {
    index.set(item.id, { item, replies: [], activity: i });
  }
  for (const node of index.values()) {
    const parent = node.item.parent_id && index.get(node.item.parent_id);
    (parent ? parent.replies : roots).push(node);
  }
  if (order === "newest") return roots.reverse();
  if (order === "recentActivity") {
    // Postorder also handles replies whose creation time ties their parent's.
    const all = [...roots];
    for (const node of all) all.push(...node.replies);
    for (const node of all.reverse()) {
      for (const reply of node.replies) node.activity = Math.max(node.activity, reply.activity);
    }
    roots.sort((a, b) => b.activity - a.activity);
  }
  return roots;
}

const message = (e: unknown) => e instanceof Error ? e.message : String(e);
const isImage = (a: Attachment) => /^image\/(jpeg|png|gif|webp|avif|bmp)$/i.test(a.mime);
const imageOf = (file: Attachment): DialogImage => ({ ...file, id: file.url });

function FileView({ file, open }: { file: Attachment; open: (image: DialogImage) => void }) {
  const [failed, setFailed] = useState(false);
  return (
    <div className="tc-file">
      {isImage(file) && (
        <button type="button" className="tc-photo" onClick={() => open(imageOf(file))}>
          <img loading="lazy" src={file.url + (failed ? "" : "?preview=320")}
            alt={file.name} onError={() => setFailed(true)} />
        </button>
      )}
      <a href={file.url} download={file.name} title={t("download") + " · " + file.name}>
        {isImage(file) ? <Download size={15} /> : <FileText size={17} />}
        <span>{file.name}</span>
        <small>{Math.ceil(file.size / 1024)} КБ</small>
      </a>
    </div>
  );
}

type DraftFile = { name: string; id: string; file?: File };
type ComposerProps = Pick<Props, "team" | "onChange"> & {
  url: string;
  editing?: TaskComment;
  parent?: TaskComment;
  cancel?: () => void;
};

function Composer({ team, url, editing, parent, cancel, onChange }: ComposerProps) {
  const [text, setText] = useState(editing?.text || "");
  const [version] = useState(editing?.version);
  const [files, setFiles] = useState<DraftFile[]>(editing?.attachments || []);
  const [mentions, setMentions] = useState(editing?.mentions || []);
  const [showTeam, setShowTeam] = useState(!!mentions.length);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const ready = !!text.trim() || !!files.length;

  function add(filesIn: FileList) {
    if (busy) return;
    const added = Array.from(filesIn);
    if (files.length + added.length > 20 || added.some(f => !f.size || f.size > 10 * 1024 * 1024)) {
      setError(t("commentFiles"));
      return;
    }
    setError("");
    setFiles([...files, ...added.map(file => ({ name: file.name, file, id: "" }))]);
  }

  async function save() {
    if (busy || !ready) return;
    setBusy(true);
    setError("");
    try {
      // Retain successful uploads if another file or the comment itself needs a retry.
      const pending = [...files];
      for (const [i, entry] of pending.entries()) {
        if (!entry.file) continue;
        const uploaded = await uploadFile(entry.file, "/api/task-uploads");
        pending[i] = { id: uploaded.id, name: uploaded.filename };
        setFiles([...pending]);
      }
      const fields = { text, mentions, attachment_ids: pending.map(f => f.id) };
      if (editing) {
        await api(url + "/" + editing.id, "PATCH", { ...fields, version });
      } else {
        await api(url, "POST", { ...fields, parent_id: parent?.id });
      }
      setText("");
      setFiles([]);
      setMentions([]);
      setShowTeam(false);
      cancel?.();
      onChange();
      if (!cancel) requestAnimationFrame(() => editor.current?.focus());
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="tc-compose"
      onDragOver={e => { if (e.dataTransfer.types.includes("Files")) e.preventDefault(); }}
      onDrop={e => {
        if (e.dataTransfer.files.length) {
          e.preventDefault();
          add(e.dataTransfer.files);
        }
      }}
    >
      {parent && <div className="tc-target"><Reply size={14} /> {t("replyTo")} {parent.author_name}</div>}
      <Textarea ref={editor} aria-label={parent ? t("reply") : t("comment")}
        placeholder={parent ? t("replyPlaceholder") : t("commentPlaceholder")}
        variant="unstyled" autosize minRows={2} maxRows={12}
        value={text} readOnly={busy} maxLength={10000} autoFocus={!!cancel}
        onChange={e => setText(e.currentTarget.value)}
        onPaste={e => {
          if (e.clipboardData.files.length) {
            e.preventDefault();
            add(e.clipboardData.files);
          }
        }}
        onKeyDown={e => {
          if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (!e.repeat) void save();
          }
        }} />
      {files.map((file, i) => (
        <div className="tc-draft-file" key={i}>
          <Paperclip size={14} />
          <span>{file.name}</span>
          <ActionIcon size="sm" color="gray" variant="subtle" disabled={busy}
            aria-label={t("removeFile") + " " + file.name}
            onClick={() => setFiles(files.filter((_, n) => n !== i))}><X size={14} /></ActionIcon>
        </div>
      ))}
      {(showTeam || !!mentions.length) && <MultiSelect
        aria-label={t("mention")} placeholder={t("mention")} size="xs" data={memberOptions(team)}
        value={mentions} onChange={setMentions} searchable disabled={busy} maxValues={50} />}
      {error && <Alert role="alert" color="red">{error}</Alert>}
      <div className="tc-bar">
        <input ref={input} type="file" multiple hidden disabled={busy}
          onChange={e => {
            if (e.currentTarget.files) add(e.currentTarget.files);
            e.currentTarget.value = "";
          }} />
        <ActionIcon variant="subtle" color="gray" aria-label={t("attach")} title={t("attach")}
          disabled={busy} onClick={() => input.current?.click()}><Paperclip size={17} /></ActionIcon>
        <ActionIcon variant="subtle" color="gray" aria-label={t("mention")} title={t("mention")}
          aria-pressed={showTeam} disabled={busy} onClick={() => setShowTeam(!showTeam)}><AtSign size={17} /></ActionIcon>
        <div className="tc-spacer" />
        {cancel && <Button variant="subtle" color="gray" size="compact-sm" disabled={busy} onClick={cancel}>{t("cancel")}</Button>}
        <Button size="xs" title={t("sendShortcut")} loading={busy} disabled={!ready} onClick={() => void save()}>
          {editing ? t("save") : parent ? t("reply") : t("addComment")}
        </Button>
      </div>
    </div>
  );
}

function CommentRow({ node, parent, depth, context }: {
  node: Thread;
  parent?: TaskComment;
  depth: number;
  context: Omit<Props, "comments"> & { url: string; open: (image: DialogImage) => void };
}) {
  const { team, userId, emoji, url, formatDate, onChange, open } = context;
  const { item, replies } = node;
  const [mode, setMode] = useState<"reply" | "edit" | null>(null);
  const [choosing, setChoosing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mine = item.author_id === userId;
  const ownReaction = item.reactions.find(r => r.user_id === userId)?.emoji;
  const initials = item.author_name.trim().split(/\s+/).slice(0, 2).map(s => s[0]).join("").toUpperCase();
  const color = parseInt(item.author_id.slice(0, 4), 16) % 360 || 155;

  async function change(emoji?: string) {
    setChoosing(false);
    if (busy || (!emoji && !window.confirm(t("deleteComment")))) return;
    setError("");
    setBusy(true);
    try {
      const path = url + "/" + item.id;
      if (emoji) {
        await api(path + "/reaction", "PUT", { emoji: emoji === ownReaction ? null : emoji });
      } else {
        await api(path, "DELETE");
      }
      onChange();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="tc-node" data-depth={depth}>
      <article className="tc-message" data-comment-id={item.id}>
        <span className="tc-avatar" style={{ backgroundColor: "hsl(" + color + " 42% 34%)" }} aria-hidden="true">
          {initials}
        </span>
        <div className="tc-content">
          <div className="tc-byline">
            <strong>{item.author_name}</strong>
            <time dateTime={item.created_at}>{formatDate(item.created_at)}</time>
            {item.edited_at && !item.deleted && <span title={formatDate(item.edited_at)}>· {t("editedComment")}</span>}
          </div>
          {item.deleted ? <em>{t("deletedComment")}</em> : <>
            {mode !== "edit" && <>
              <div className="tc-body" dir="auto">
                {parent && <span className="tc-addressee">@{parent.author_name}</span>}
                {item.mentions.filter(id => id !== parent?.author_id).map(id => {
                  const name = team.find(m => m.id === id)?.name;
                  return name && <span key={id} className="tc-addressee">@{name}</span>;
                })}
                {item.text}
              </div>
              {!!item.attachments.length && <div className="tc-files">
                {item.attachments.map(file => <FileView key={file.id} file={file} open={open} />)}
              </div>}
              <div className="tc-bar tc-actions">
                {Array.from(new Set(item.reactions.map(r => r.emoji))).map(symbol => {
                  const names = item.reactions.filter(r => r.emoji === symbol).map(r => r.name);
                  return <button key={symbol} type="button" className="tc-pill" aria-pressed={symbol === ownReaction}
                    disabled={busy} title={names.join(", ")} onClick={() => void change(symbol)}>
                    {symbol} <span>{names.length}</span>
                  </button>;
                })}
                <ActionIcon size="sm" variant="subtle" color="gray" title={t("reply")} aria-label={t("reply")}
                  onClick={() => setMode("reply")}><Reply size={15} /></ActionIcon>
                <Popover opened={choosing} onChange={setChoosing} position="top" shadow="sm" radius="lg" trapFocus>
                  <Popover.Target>
                    <ActionIcon size="sm" variant="subtle" color="gray" title={t("react")} aria-label={t("react")}
                      disabled={busy} onClick={() => setChoosing(!choosing)}><SmilePlus size={15} /></ActionIcon>
                  </Popover.Target>
                  <Popover.Dropdown p={6}>
                    <div className="tc-emojis">
                      {emoji.map(symbol => <button key={symbol} type="button" aria-pressed={symbol === ownReaction}
                        onClick={() => void change(symbol)}>{symbol}</button>)}
                    </div>
                  </Popover.Dropdown>
                </Popover>
                {mine && <>
                  <ActionIcon size="sm" variant="subtle" color="gray" title={t("edit")} aria-label={t("edit")}
                    disabled={busy || !!mode} onClick={() => setMode("edit")}><Pencil size={14} /></ActionIcon>
                  <ActionIcon size="sm" variant="subtle" color="gray" title={t("remove")} aria-label={t("remove")}
                    disabled={busy || !!mode} onClick={() => void change()}><Trash2 size={14} /></ActionIcon>
                </>}
              </div>
            </>}
            {error && <Alert role="alert" color="red">{error}</Alert>}
            {mode && <Composer url={url} team={team} onChange={onChange} cancel={() => setMode(null)}
              editing={mode === "edit" ? item : undefined} parent={mode === "reply" ? item : undefined} />}
          </>}
        </div>
      </article>
      {!!replies.length && <ol className={depth < 3 ? "tc-children" : "tc-deep"}>
        {replies.map(child => <CommentRow key={child.item.id} node={child} context={context}
          parent={item} depth={depth + 1} />)}
      </ol>}
    </li>
  );
}

export function TaskComments({ comments, openedImage, setOpenedImage, ...props }: Props & {
  openedImage: DialogImage | null;
  setOpenedImage: (image: DialogImage | null) => void;
}) {
  const { taskId, userId, team, onChange } = props;
  const url = "/api/tasks/" + taskId + "/comments";
  const storageKey = "tasks.commentOrder." + userId;
  const [order, setOrder] = useState<Order>(() => {
    try {
      const value = localStorage.getItem(storageKey);
      if (value === "newest" || value === "recentActivity") return value;
    } catch { /* Storage is optional. */ }
    return "oldest";
  });
  const images = comments.flatMap(c => c.attachments.filter(isImage).map(imageOf));
  const context = { ...props, url, open: setOpenedImage };
  return (
    <section className="tc-thread" aria-label={t("comments")}>
      <div className="tc-heading">
        <h3>{t("comments")} <span>{comments.filter(c => !c.deleted).length}</span></h3>
        <label title={order === "recentActivity" ? t("activeHint") : t("commentOrder")}>
          <ArrowDownWideNarrow size={16} />
          <select aria-label={t("commentOrder")} value={order}
            onChange={e => {
              const value = e.currentTarget.value as Order;
              setOrder(value);
              try { localStorage.setItem(storageKey, value); } catch { /* In-memory only. */ }
            }}>
            {(["newest", "oldest", "recentActivity"] as const).map(value =>
              <option key={value} value={value}>{t(value)}</option>)}
          </select>
        </label>
      </div>
      <ol className="tc-roots">
        {threads(comments, order).map(node => <CommentRow key={node.item.id} node={node} depth={0} context={context} />)}
      </ol>
      <Composer url={url} team={team} onChange={onChange} />
      {openedImage && <ImageViewer initialImage={openedImage} images={images} onClose={() => setOpenedImage(null)} />}
    </section>
  );
}
