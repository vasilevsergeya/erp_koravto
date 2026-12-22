import { useEffect, useState } from "react";
import { api } from "./api";
import type { Delivery } from "./TrackingNumber";

const interval = 5 * 60_000;
const final = new Set(["delivered", "returned", "cancelled"]);
const listeners = new Map<string, Set<(data: Delivery) => void>>();
let timer: number | undefined;
let due = Infinity;

function schedule(delay = interval) {
  if (!listeners.size) {
    window.clearTimeout(timer);
    document.removeEventListener("visibilitychange", refresh);
    due = Infinity;
  } else if (Date.now() + delay < due) {
    window.clearTimeout(timer);
    due = Date.now() + delay;
    timer = window.setTimeout(refresh, delay);
  }
}

// Only read ERP's cached statuses. Multiple views of the same label share one request.
async function refresh() {
  if (document.hidden) {
    document.addEventListener("visibilitychange", refresh, { once: true });
    return;
  }
  due = Infinity;
  const keys = [...listeners.keys()];
  for (let start = 0; start < keys.length && !document.hidden; start += 200) {
    const ids = keys.slice(start, start + 200).filter(id => listeners.has(id));
    if (!ids.length) continue;
    const targets = ids.map(id => [...(listeners.get(id) ?? [])]);
    const result = await api<Record<string, Delivery>>("/api/shipment-statuses", "POST", { ids })
      .catch(() => null);
    ids.forEach((id, index) => {
      const data = result?.[id];
      if (data) for (const notify of targets[index]) {
        if (listeners.get(id)?.has(notify)) notify(data);
      }
    });
  }
  schedule();
}

export function useDelivery(initial: Delivery) {
  const [update, setUpdate] = useState<{ source: Delivery; data: Delivery }>();
  const data = update?.source === initial ? update.data : initial;
  const id = !final.has(data.status) && initial.document_id;
  useEffect(() => {
    if (!id) return;
    const notify = (next: Delivery) => setUpdate({ source: initial, data: next });
    const group = listeners.get(id) ?? new Set<typeof notify>();
    group.add(notify);
    listeners.set(id, group);
    schedule(initial.status === "pending" && !initial.unavailable ? 75_000 : interval);
    return () => {
      group.delete(notify);
      if (!group.size) listeners.delete(id);
      if (!listeners.size) schedule();
    };
  }, [id, initial]);
  return data;
}
