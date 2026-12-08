/// <reference types="vite/client" />
import { createInstance } from "i18next";

export const languages: Record<string, string> = {
  en: "English",
  ru: "Русский",
  ar: "العربية",
  fr: "Français",
  es: "Español",
  pt: "Português",
  he: "עברית",
};
const files = import.meta.glob<{ default: Record<string, string> }>(
  "./shop-locales/*.json",
  { eager: true },
);
const resources: Record<string, { translation: Record<string, string> }> = {
  en: { translation: {} },
};
for (const [path, file] of Object.entries(files)) {
  const language = path.split("/").pop()!.split(".")[0];
  if (language in languages)
    resources[language] = { translation: file.default };
}
const i18n = createInstance();
void i18n.init({
  lng: "en",
  fallbackLng: "en",
  resources,
  keySeparator: false,
  nsSeparator: false,
  initImmediate: false,
  interpolation: { escapeValue: false },
});
export function selectShopLanguage(language: string) {
  const selected = language in languages ? language : "en";
  void i18n.changeLanguage(selected);
  const contentLanguage = resources[selected] ? selected : "en";
  document.documentElement.lang = contentLanguage;
  document.documentElement.dir = ["ar", "he"].includes(contentLanguage)
    ? "rtl"
    : "ltr";
  return selected;
}
export const t = (key: string, values: Record<string, string | number> = {}) =>
  i18n.t(key, values);
