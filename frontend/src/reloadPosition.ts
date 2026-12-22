import { useLayoutEffect, useRef, useState } from "react";

// pagehide still has the final scroll offsets, but changing history.state
// during a reload is too late in some browsers. Only consume this tab's
// snapshot on an actual reload, never on a new tab or a normal navigation.
export function useReloadPosition<T>(userId: string, view: string, read: () => T): T | undefined {
  const key = "crm-reload:" + view;
  const [saved] = useState<T | undefined>(() => {
    const navigation = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
    if (navigation?.type !== "reload") return;
    try {
      const entry = JSON.parse(sessionStorage.getItem(key) || "null");
      if (entry?.userId === userId && entry.path === location.pathname) return entry.position;
    } catch { /* Storage may be disabled or stale. */ }
  });
  const current = useRef(read);
  useLayoutEffect(() => { current.current = read; });
  useLayoutEffect(() => {
    try { sessionStorage.removeItem(key); } catch { /* Optional storage. */ }
    const save = () => {
      try {
        sessionStorage.setItem(key, JSON.stringify({ userId, path: location.pathname, position: current.current() }));
      } catch { /* A storage limit must not interfere with navigation. */ }
    };
    window.addEventListener("pagehide", save);
    return () => window.removeEventListener("pagehide", save);
  }, [key, userId]);
  return saved;
}
