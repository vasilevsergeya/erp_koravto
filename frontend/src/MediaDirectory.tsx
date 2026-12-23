import { useState } from "react";
import { Alert, Button, Loader, Modal, NativeSelect, TextInput } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, ImageOff, Search } from "lucide-react";
import { api } from "./api";

type Media = {
  id: number;
  part_number: string;
  nomenclature_type: string;
  kind: "photo" | "scheme";
  model_code: string | null;
  position: string | null;
};
type MediaBatch = { items: Media[]; next: number | null };
const caption = (item: Media) => [
  item.kind === "photo" ? "Фото" : "Схема", item.nomenclature_type, item.model_code,
  item.position && "Поз. " + item.position,
].filter(Boolean).join(" · ");

function MediaImage({ item }: { item: Media }) {
  const [failed, setFailed] = useState(false);
  return failed ? <span className="directory-unavailable"><ImageOff size={20} />Изображение недоступно</span>
    : <img alt={item.part_number + " · " + caption(item)} loading="lazy"
        src={`/api/nomenclature/media/${item.id}/image`} onError={() => setFailed(true)} />;
}

function Gallery({ q, kind }: { q: string; kind: string }) {
  const [pages, setPages] = useState([0]);
  const [selected, setSelected] = useState<Media | null>(null);
  const [zoom, setZoom] = useState(false);
  const after = String(pages[pages.length - 1]);
  const result = useQuery({
    queryKey: ["nomenclature", "media", q, kind, after],
    queryFn: () => {
      const params = new URLSearchParams({ q, after, limit: "24" });
      if (kind) params.set("kind", kind);
      return api<MediaBatch>("/api/nomenclature/media?" + params);
    },
    staleTime: 30_000,
  });
  if (result.isPending) return <div className="loading"><Loader aria-label="Загрузка" /></div>;
  if (result.isError) return <Alert color="red" title={result.error.message}>
    <Button size="xs" variant="default" onClick={() => void result.refetch()}>Повторить</Button>
  </Alert>;
  const { items, next } = result.data;
  if (!items.length) return <p className="directory-empty" role="status">Фотографии и схемы не найдены</p>;
  const turn = (newPages: number[]) => {
    setPages(newPages);
    window.scrollTo(0, 0);
  };
  return <>
    <div className="directory-gallery">
      {items.map(item => <button key={item.id} type="button" onClick={() => { setZoom(false); setSelected(item); }}>
        <div className="directory-preview"><MediaImage item={item} /></div>
        <strong>{item.part_number}</strong>
        <small>{caption(item)}</small>
      </button>)}
    </div>
    <div className="directory-paging">
      <span>Страница {pages.length}</span>
      <Button variant="default" size="xs" disabled={pages.length === 1} leftSection={<ChevronLeft size={14} />}
        onClick={() => turn(pages.slice(0, -1))}>Назад</Button>
      <Button variant="default" size="xs" disabled={next === null} rightSection={<ChevronRight size={14} />}
        onClick={() => next !== null && turn([...pages, next])}>Далее</Button>
    </div>
    {selected && <Modal opened size="min(94vw, 1280px)" centered onClose={() => setSelected(null)}
      title={<strong>{selected.part_number} · {caption(selected)}</strong>} closeButtonProps={{ "aria-label": "Закрыть" }}>
      <div className="directory-viewer">
        <button type="button" aria-label={zoom ? "Уменьшить" : "Увеличить"} aria-pressed={zoom}
          onClick={() => setZoom(!zoom)}><MediaImage item={selected} /></button>
      </div>
    </Modal>}
  </>;
}

export function MediaDirectory() {
  const [input, setInput] = useState("");
  const [q] = useDebouncedValue(input.trim().toUpperCase(), 250);
  const [kind, setKind] = useState("");
  return <section className="surface directory-list">
    <div className="directory-tools">
      <TextInput type="search" maxLength={100} aria-label="Поиск по артикулу" placeholder="Артикул или его начало"
        value={input} onChange={e => setInput(e.currentTarget.value)} leftSection={<Search size={16} />} />
      <NativeSelect aria-label="Тип изображения" value={kind} onChange={e => setKind(e.currentTarget.value)}
        data={[{ value: "", label: "Все изображения" }, { value: "photo", label: "Фотографии" }, { value: "scheme", label: "Схемы" }]} />
    </div>
    <Gallery key={JSON.stringify([q, kind])} q={q} kind={kind} />
  </section>;
}
