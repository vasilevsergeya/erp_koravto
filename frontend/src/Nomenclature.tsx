import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Loader, Modal, NativeSelect, TextInput } from "@mantine/core";
import { ChevronLeft, ChevronRight, Search } from "lucide-react";
import { useTranslation } from "react-i18next";
import { api } from "./api";
import "./nomenclature.css";

type Part = {
  stock_mode: string; stock_available: boolean | null; stock_qty: number | null;
  part_number: string; nomenclature_type: string; english_name: string | null; korean_name: string | null;
  price_krw: number | null; extra_markup_krw: number; sale_price_usd: number | null; hs_code: string | null;
  net_weight_kg: number | null; length_cm: number | null; width_cm: number | null;
  height_cm: number | null; cube_volume_cm3: number | null; model_count: number; newest_year: number | null;
};
type Model = { brand: string; model_code: string; name_en: string | null; name_ko: string | null; year: number | null };
type PartKey = Pick<Part, "part_number" | "nomenclature_type">;
type Page = { items: Part[]; next: string | null; next_type: string | null };
const labels = {
  ru: {
    compatibleNumbers: "Совместимые каталожные номера из 1С", noCompatibleNumbers: "В 1С не указаны совместимые номера.",
    unit: "шт.", media: "Фото и схемы", photo: "Фото детали", scheme: "Схема", position: "поз.",
    mediaError: "Не удалось открыть изображение из S3.", supply: "Что поставляется взамен",
    replaces: "Какие артикулы заменяет", option: "Комплектация", from: "С даты", until: "По дату",
    fields: ["Артикул", "Тип", "Наименование EN", "Наименование KO", "Закупочная цена, ₩", "Доп. наценка, ₩", "Цена, USD", "HS-код", "Вес, кг", "Размеры Д × Ш × В, см", "Совместимых моделей", "Год новейшей модели", "Остаток"],
    search: "Поиск по артикулу", placeholder: "Артикул целиком или первые символы",
    empty: "Артикулы не найдены", loading: "Загрузка…", error: "Не удалось загрузить каталог",
    retry: "Повторить", prev: "Назад", next: "Далее", page: "Страница", models: "Совместимые модели",
    brand: "Марка", modelEn: "Модель EN", modelKo: "Модель KO", year: "Год", code: "Код модели",
    allBrands: "Все марки", modelCount: "Моделей", emptyDirectory: "В справочнике пока нет моделей", cube: "условный куб",
    noModels: "В каталоге нет данных о совместимых моделях", close: "Закрыть",
  },
  en: {
    compatibleNumbers: "Compatible part numbers from 1C", noCompatibleNumbers: "No compatible part numbers listed in 1C.",
    unit: "pcs.", media: "Photos and diagrams", photo: "Part photo", scheme: "Diagram", position: "pos.",
    mediaError: "Could not load the image from S3.", supply: "Supplied in place of this part",
    replaces: "Original numbers replaced by this part", option: "Option", from: "Valid from", until: "Valid until",
    fields: ["Part number", "Type", "English name", "Korean name", "Purchase price, ₩", "Extra markup, ₩", "Price, USD", "HS code", "Weight, kg", "L × W × H, cm", "Compatible models", "Latest model year", "Stock"],
    search: "Search by part number", placeholder: "Full part number or first characters",
    empty: "No matching parts", loading: "Loading…", error: "Could not load the catalog",
    retry: "Retry", prev: "Previous", next: "Next", page: "Page", models: "Compatible models",
    brand: "Brand", modelEn: "Model EN", modelKo: "Model KO", year: "Year", code: "Model code",
    allBrands: "All makes", modelCount: "Models", emptyDirectory: "No models in the directory yet", cube: "equivalent cube",
    noModels: "No compatible models recorded", close: "Close",
  },
};

function useLabels() {
  const { i18n } = useTranslation();
  const en = i18n.language.startsWith("en");
  return { copy: en ? labels.en : labels.ru, locale: en ? "en-US" : "ru-RU" };
}

export function NomenclatureCount() {
  const { copy, locale } = useLabels();
  const { data } = useQuery({
    queryKey: ["nomenclature", "summary"],
    queryFn: () => api<{ unique_articles: number }>("/api/nomenclature/summary"),
    staleTime: 30_000,
  });
  return data ? ` (${data.unique_articles.toLocaleString(locale)}\u00a0${copy.unit})` : null;
}

function cells(p: Part, locale: string, cube: string) {
  function num(v: number | null, digits?: number) {
    return v == null ? "—" : v.toLocaleString(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits ?? 4 });
  }
  const dims = [p.length_cm, p.width_cm, p.height_cm];
  const size = dims.every(v => v == null) ? "—" : dims.map(v => num(v)).join(" × ");
  return [p.part_number, p.nomenclature_type, p.english_name || "—", p.korean_name || "—", num(p.price_krw), num(p.extra_markup_krw), num(p.sale_price_usd, 2),
    p.hs_code || "—", num(p.net_weight_kg), p.cube_volume_cm3 == null ? size : `${size} (${cube})`,
    num(p.model_count), p.newest_year ?? "—", p.stock_mode === "unknown" ? "—" : p.stock_mode === "quantity" ? num(p.stock_qty, 0) : (locale.startsWith("ru") ? (p.stock_available ? "Есть" : "Нет") : (p.stock_available ? "In stock" : "Out of stock"))];
}

function ErrorState({ retry }: { retry: () => void }) {
  const { copy } = useLabels();
  return <Alert color="red" title={copy.error}><Button variant="light" size="xs" onClick={retry}>{copy.retry}</Button></Alert>;
}

type CardModel = Omit<Model, "brand" | "model_code"> & { brand: string | null; model_code: string | null };

function ModelTable({ models }: { models: CardModel[] }) {
  const { copy } = useLabels();
  return <table className="nom-table">
    <thead><tr>{[copy.brand, copy.modelEn, copy.modelKo, copy.year, copy.code].map(h => <th key={h}>{h}</th>)}</tr></thead>
    <tbody>{models.map(m => <tr key={JSON.stringify([m.brand, m.model_code, m.name_en, m.year])}>
      <td>{m.brand || "—"}</td><td>{m.name_en || "—"}</td><td lang="ko">{m.name_ko || "—"}</td><td>{m.year ?? "—"}</td><td>{m.model_code || "—"}</td>
    </tr>)}</tbody>
  </table>;
}

export function CatalogModels() {
  const { copy, locale } = useLabels();
  const [brand, setBrand] = useState("");
  const result = useQuery({
    queryKey: ["nomenclature", "models"],
    queryFn: () => api<{ items: Model[] }>("/api/nomenclature/models"),
    staleTime: 30_000,
  });
  if (result.isPending) return <Loader size="sm" aria-label={copy.loading} />;
  if (result.isError) return <ErrorState retry={() => result.refetch()} />;
  const models = result.data.items;
  const brands = Array.from(new Set(models.map(model => model.brand)));
  const visible = brand ? models.filter(model => model.brand === brand) : models;
  return <section className="surface nom-section">
    <div className="nom-search nom-directory-tools">
      <NativeSelect label={copy.brand} value={brand} onChange={event => setBrand(event.currentTarget.value)}
        data={[{ value: "", label: copy.allBrands }, ...brands.map(value => ({ value, label: value }))]} />
      <span role="status">{copy.modelCount}: {visible.length.toLocaleString(locale)}</span>
    </div>
    {visible.length ? <div className="nom-scroll nom-directory"><ModelTable models={visible} /></div>
      : <p className="nom-status">{copy.emptyDirectory}</p>}
  </section>;
}

type Replacement = {
  number: string; model_code: string; model_name: string; has_card: number;
  option_code: string; valid_from: string; valid_until: string; epc_group: string; position: string;
};
type Media = { id: number; kind: "photo" | "scheme"; model_code: string; position: string };
type Detail = { article: Part; models: CardModel[]; compatible_numbers?: string[]; replacements?: Replacement[]; replaces?: Replacement[]; media?: Media[] };

function EpcGallery({ media, number }: { media: Media[]; number: string }) {
  const { copy } = useLabels();
  const [index, setIndex] = useState(0);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const image = media[index];
  if (!image) return null;
  const caption = image.kind === "photo" ? copy.photo : `${copy.scheme} · ${image.model_code} · ${copy.position} ${image.position}`;
  function move(delta: number) {
    setFailed(false);
    setIndex(value => (value + delta + media.length) % media.length);
  }
  return <section className="nom-gallery" aria-label={copy.media}>
    <div className="nom-image">
      {failed ? <div role="status">{copy.mediaError} <Button size="xs" variant="subtle" onClick={() => {
        setFailed(false);
        setAttempt(n => n + 1);
      }}>{copy.retry}</Button></div> :
        <img key={image.id} src={`/api/nomenclature/media/${image.id}?v=${attempt}`} alt={`${number} · ${caption}`}
          referrerPolicy="no-referrer" onError={() => setFailed(true)} />}
    </div>
    <div className="nom-gallery-controls">
      <Button variant="default" size="xs" aria-label={copy.prev} disabled={media.length < 2}
        onClick={() => move(-1)}><ChevronLeft size={16} /></Button>
      <span aria-live="polite">{caption} · {index + 1} / {media.length}</span>
      <Button variant="default" size="xs" aria-label={copy.next} disabled={media.length < 2}
        onClick={() => move(1)}><ChevronRight size={16} /></Button>
    </div>
  </section>;
}

function ReplacementTable({ title, rows, open }: { title: string; rows: Replacement[]; open: (number: string) => void }) {
  const { copy } = useLabels();
  if (!rows.length) return null;
  const date = (s: string) => /^\d{8}$/.test(s) ? [s.slice(0,4),s.slice(4,6),s.slice(6)].join("-") : s || "—";
  return <section className="nom-replacements">
    <h3 className="nom-models-heading">{title}</h3>
    <div className="nom-scroll"><table className="nom-table">
      <thead><tr>{[copy.fields[0],copy.modelEn,copy.option,copy.from,copy.until].map(s => <th key={s}>{s}</th>)}</tr></thead>
      <tbody>{rows.map(r => <tr key={JSON.stringify(r)}>
        <td>{r.has_card ? <button className="nom-part-link" onClick={() => open(r.number)}>
          {r.number}</button> : r.number}</td><td>{r.model_name} ({r.model_code})</td>
        <td>{r.option_code || "—"}</td><td>{date(r.valid_from)}</td><td>{date(r.valid_until)}</td>
      </tr>)}</tbody>
    </table></div>
  </section>;
}

function PartCard({ part, close, open }: { part: PartKey; close: () => void; open: (key: PartKey) => void }) {
  const { copy, locale } = useLabels();
  const { part_number: number, nomenclature_type } = part;
  const detail = useQuery({
    queryKey: ["nomenclature", "article", number, nomenclature_type],
    queryFn: () => api<Detail>("/api/nomenclature/article?" + new URLSearchParams({ number, nomenclature_type })),
  });
  const result = detail.data;
  const openRelated = (number: string) => open({part_number: number, nomenclature_type: result?.article.nomenclature_type ?? nomenclature_type});
  return <Modal opened onClose={close} title={<strong className="nom-number">{number}</strong>}
    closeButtonProps={{ "aria-label": copy.close }} size="xl" centered>
    {detail.isPending ? <Loader aria-label={copy.loading} /> : detail.isError ? <ErrorState retry={() => detail.refetch()} /> : result && <>
      {result.media && <EpcGallery media={result.media} number={number} />}
      <dl className="nom-facts">{cells(result.article, locale, copy.cube).slice(1).map((value, i) =>
        <div key={i}><dt>{copy.fields[i + 1]}</dt><dd>{value}</dd></div>)}</dl>
      <ReplacementTable rows={result.replacements ?? []} title={copy.supply} open={openRelated} />
      <ReplacementTable rows={result.replaces ?? []} title={copy.replaces} open={openRelated} />
      {result.compatible_numbers && <section>
        <h3 className="nom-models-heading">{copy.compatibleNumbers}</h3>
        {result.compatible_numbers.length > 0
          ? <ul>{result.compatible_numbers.map(value => <li key={value}>{value}</li>)}</ul>
          : <p>{copy.noCompatibleNumbers}</p>}
      </section>}
      <h3 className="nom-models-heading">{copy.models} <span>({result.models.length})</span></h3>
      {result.models.length === 0 ? <p>{copy.noModels}</p> : <div className="nom-scroll nom-models">
        <ModelTable models={result.models} />
      </div>}
    </>}
  </Modal>;
}

function PartsTable({ query, open }: { query: string; open: (part: PartKey) => void }) {
  const { copy, locale } = useLabels();
  const [pages, setPages] = useState([{ after: "", after_type: "" }]);
  const cursor = pages[pages.length - 1];
  const result = useQuery({
    queryKey: ["nomenclature", "list", query, cursor],
    queryFn: () => api<Page>("/api/nomenclature?" + new URLSearchParams({ q: query, ...cursor })),
  });
  if (result.isPending) return <div className="nom-status"><Loader size="sm" aria-label={copy.loading} /></div>;
  if (result.isError) return <ErrorState retry={() => result.refetch()} />;
  const { items, next, next_type } = result.data;
  if (!items.length) return <p className="nom-status" role="status">{copy.empty}</p>;
  return <>
    <div className="nom-scroll nom-list"><table className="nom-table">
      <thead><tr>{copy.fields.map(h => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>{items.map(p => <tr key={JSON.stringify([p.part_number, p.nomenclature_type])} onClick={() => open(p)}>
        <td><button className="nom-part-link" type="button">{p.part_number}</button></td>
        {cells(p, locale, copy.cube).slice(1).map((v, i) => <td key={i} lang={i === 2 ? "ko" : undefined}>{v}</td>)}
      </tr>)}</tbody></table></div>
    <div className="nom-pages"><span>{copy.page} {pages.length}</span>
      <Button size="xs" variant="default" disabled={pages.length === 1} leftSection={<ChevronLeft size={14} />}
        onClick={() => setPages(p => p.slice(0, -1))}>{copy.prev}</Button>
      <Button size="xs" variant="default" disabled={!next} rightSection={<ChevronRight size={14} />}
        onClick={() => next && next_type && setPages(p => [...p, { after: next, after_type: next_type }])}>{copy.next}</Button>
    </div>
  </>;
}

export function Nomenclature() {
  const { copy } = useLabels();
  const [input, setInput] = useState("");
  const [query, setQuery] = useState("");
  const [part, setPart] = useState<PartKey | null>(() => {
    const params = new URLSearchParams(location.search);
    const number = params.get("number");
    const kind = params.get("type");
    return number && kind ? { part_number: number, nomenclature_type: kind } : null;
  });
  function selectPart(key: PartKey | null) {
    const url = new URL(location.href);
    if (key) {
      url.searchParams.set("number",key.part_number);
      url.searchParams.set("type",key.nomenclature_type);
    } else {
      url.searchParams.delete("number");
      url.searchParams.delete("type");
    }
    history.replaceState(history.state,"",url);
    setPart(key);
  }
  useEffect(() => {
    const timeout = window.setTimeout(() => setQuery(input.trim().toUpperCase()), 220);
    return () => window.clearTimeout(timeout);
  }, [input]);
  return <section className="surface nom-section">
    <div className="nom-search"><TextInput type="search" label={copy.search} placeholder={copy.placeholder}
      leftSection={<Search size={16} />} maxLength={100} value={input} onChange={e => setInput(e.currentTarget.value)} /></div>
    <PartsTable key={query} query={query} open={selectPart} />
    {part && <PartCard key={JSON.stringify(part)} part={part} open={selectPart} close={() => selectPart(null)} />}
  </section>;
}
