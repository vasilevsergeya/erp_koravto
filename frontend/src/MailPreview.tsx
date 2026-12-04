import { useEffect, useRef, useState } from "react";

export function MailPreview({ url, name, onOpen }: { url: string; name: string; onOpen: () => void }) {
  const button = useRef<HTMLButtonElement>(null);
  const retry = useRef<number | undefined>(undefined);
  const [size, setSize] = useState(0);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const element = button.current;
    if (!element) return;
    const measure = () => {
      const px = element.clientWidth * (window.devicePixelRatio || 1);
      if (px) setSize(px <= 160 ? 160 : px <= 320 ? 320 : 640);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => { observer.disconnect(); window.clearTimeout(retry.current); };
  }, [url]);
  const src = url + (url.includes("?") ? "&" : "?") + "preview=" + size + (attempt ? "&retry=" + attempt : "");
  return <button type="button" ref={button} className="crm-mail-preview" aria-haspopup="dialog"
    aria-label={name} onClick={onOpen}>
    {size > 0 && <img loading="lazy" decoding="async" src={src} alt={name} onError={() => {
      if (attempt < 6) {
        window.clearTimeout(retry.current);
        retry.current = window.setTimeout(() => setAttempt(n => n + 1), Math.min(30000, 2000 * 2 ** attempt));
      }
    }} />}
  </button>;
}
