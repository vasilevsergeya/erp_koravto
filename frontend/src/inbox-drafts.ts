import type { Message } from "./api";

export type InsertedTemplate = { start: number; end: number; proof?: string; legacy_text?: string };
export type OpenedDraft = { language: string; optionCode?: string };

// Track the inserted part of the editor through a contiguous textarea edit.
// Insertions just before or after a template belong to the manager's surrounding text.
export function moveTemplates(items: InsertedTemplate[], before: string, after: string) {
  let start = 0, oldEnd = before.length, newEnd = after.length;
  while (start < oldEnd && start < newEnd && before[start] === after[start]) start++;
  while (oldEnd > start && newEnd > start && before[oldEnd - 1] === after[newEnd - 1]) {
    oldEnd--; newEnd--;
  }
  const delta = newEnd - oldEnd;
  let assigned = false;
  return items.map(item => {
    // Appending a digit directly to a final number changes that number.
    if (item.end === start && start === oldEnd && /\d/.test(before[start - 1] || "")
        && /^\d/.test(after.slice(start, newEnd)))
      return { ...item, end: item.end + delta };
    if (item.end <= start) return item;
    if (item.start >= oldEnd) return { ...item, start: item.start + delta, end: item.end + delta };
    const left = item.start < start ? item.start : assigned ? newEnd : start;
    assigned = true;
    return { ...item, start: left, end: item.end >= oldEnd ? item.end + delta : newEnd };
  });
}

export type ComposerDraft = {
  text: string;
  file: File | null;
  attachment: string | null;
  note: boolean;
  quoted: Message | null;
  sendId: string;
  templateProofs?: string[];
  insertedTemplates?: InsertedTemplate[];
  openedDraft?: OpenedDraft;
  aiDraftId?: string | null;
  sourceLanguage?: string;
  targetLanguage?: string | null;
};
// Files stay in memory across a session handoff; text survives a page reload too.
const memory = new Map<string, ComposerDraft>();
const key = (user: string, conversation: string) =>
  `crm-draft:${user}:${conversation}`;
export function loadDraft(
  user: string,
  conversation: string | null,
): ComposerDraft | undefined {
  if (!conversation) return;
  const name = key(user, conversation);
  if (memory.has(name)) return memory.get(name);
  try {
    const raw = sessionStorage.getItem(name);
    if (!raw) return;
    const value = JSON.parse(raw);
    if (typeof value.text !== "string" || typeof value.sendId !== "string")
      return;
    return { ...value, file: null };
  } catch {
    /* Storage may be disabled; in-memory drafts still work. */
  }
}
export function saveDraft(
  user: string,
  conversation: string,
  value: ComposerDraft,
) {
  memory.set(key(user, conversation), value);
  try {
    sessionStorage.setItem(
      key(user, conversation),
      JSON.stringify({ ...value, file: null }),
    );
  } catch {
    /* Do not lose the editor when browser storage is full. */
  }
}
export function removeDraft(user: string, conversation: string) {
  memory.delete(key(user, conversation));
  try {
    sessionStorage.removeItem(key(user, conversation));
  } catch {
    /* optional storage */
  }
}
