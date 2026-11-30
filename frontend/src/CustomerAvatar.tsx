const flags = new URL("./assets/country-flags.webp", import.meta.url).href;
import { useState } from "react";
import type { Conversation } from "./api";

export function CustomerAvatar({ c }: { c: Conversation }) {
  const [failed, setFailed] = useState("");
  const code = /^[A-Z]{2}$/.test(c.phone_country || "")
    ? c.phone_country
    : undefined;
  const initials = (c.display_name || c.name || "?")
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((s) => Array.from(s)[0])
    .join("")
    .toUpperCase();
  const tip = [
    code
      ? new Intl.DisplayNames(["ru"], { type: "region" }).of(code)
      : "Страна неизвестна",
    c.client_number,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <span className="crm-avatar" title={tip} aria-label={tip}>
      {c.avatar_url && c.avatar_url !== failed ? (
        <img
          alt=""
          loading="lazy"
          src={c.avatar_url}
          onError={() => setFailed(c.avatar_url || "")}
        />
      ) : code ? (
        <span aria-hidden="true" style={{display: "inline-block", width: 24, height: 18,
          backgroundImage: `url(${flags})`, backgroundSize: "624px 468px",
          backgroundPosition: `-${(code.charCodeAt(1)-65)*24}px -${(code.charCodeAt(0)-65)*18}px`}} />
      ) : (
        initials
      )}
    </span>
  );
}
