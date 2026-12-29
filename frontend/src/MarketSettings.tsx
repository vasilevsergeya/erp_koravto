import { useRef, useState } from "react";
import { Button, Checkbox, Group as FieldGroup, NativeSelect, Textarea, TextInput } from "@mantine/core";

type Group = {
  key: string;
  title: string;
  kind: "market" | "rhd";
  enabled: boolean;
  names: string[];
  prefixes: string[];
};

export type MarketConfig = {
  market_enabled: boolean;
  order_warnings_enabled: boolean;
  order_lookup_days: number;
  order_delay_days: number;
  order_status_enabled: boolean;
  order_work_statuses: string[];
  rhd_countries: string[];
  cyrillic_countries: string[];
  part_groups: Group[];
  unit_names: string[];
  unit_prefixes: string[];
};

type ListKind = "countries" | "names" | "prefixes";
const kinds = [
  { value: "market", label: "Рынок" },
  { value: "rhd", label: "Правый руль" },
];
const workStatuses = ["Заказ принят", "Ждем товары", "Частично получен"];
const terms = [
  ["order_lookup_days", "Срок поиска заказа без номера, дней"],
  ["order_delay_days", "Обычный срок заказа, дней"],
] as const;

function invalidDays(days: number) {
  return !Number.isInteger(days) || days < 1 || days > 365;
}

export function confirmOrderStatuses(before: MarketConfig, after: MarketConfig) {
  if (!after.order_status_enabled) return true;
  const statuses = after.order_work_statuses;
  if (before.order_status_enabled && before.order_work_statuses.length === statuses.length &&
      statuses.every(status => before.order_work_statuses.includes(status))) return true;
  return window.confirm("Владелец утвердил этот список статусов для подготовки черновиков?\n\n" +
    statuses.join("\n") + "\n\nЕсли согласования ещё нет, нажмите «Отмена» и сохраните список с выключенной настройкой.");
}

function parseList(raw: string, kind: ListKind) {
  // Commas and spaces may be part of a catalog name.
  const values = raw.split(kind === "names" ? /\r?\n/ : /[\s,;]+/);
  return [...new Set(values.map(v => v.trim().toUpperCase()).filter(Boolean))];
}

function listError(values: string[], kind: ListKind) {
  const limit = kind === "countries" ? 249 : 2000;
  if (values.length > limit) return "Допустимо до " + limit + " значений";
  if (kind === "names") {
    const index = values.findIndex(v => v.length > 128 || !/[\p{L}\p{N}_]/u.test(v));
    if (index >= 0) return "Проверьте название №" + (index + 1) + ". Нужна хотя бы одна буква или цифра. Максимум 128 знаков.";
  } else {
    const pattern = kind === "countries" ? /^[A-Z]{2}$/ : /^[A-Z0-9.]{5}$/;
    const bad = values.find(v => !pattern.test(v));
    if (bad) return "Проверьте код «" + bad.slice(0, 20) + "»";
  }
}

function groupError(group: Group) {
  if (!group.title.trim()) return "Укажите название группы";
  if (!group.names.length && !group.prefixes.length) return "Добавьте название из каталога или начало номера";
  return listError(group.names, "names") || listError(group.prefixes, "prefixes");
}

export function marketError(c: MarketConfig) {
  for (const [key, label] of terms) {
    if (invalidDays(c[key])) return label + ". Укажите целое число от 1 до 365.";
  }
  if (c.order_status_enabled && !c.order_work_statuses.length)
    return "Выберите хотя бы один утверждённый статус заказа или выключите подготовку ответа.";
  if (c.order_work_statuses.some(status => !workStatuses.includes(status)))
    return "Проверьте список разрешённых статусов заказа.";
  const countries = listError(c.rhd_countries, "countries");
  if (countries) return "Страны с левосторонним движением. " + countries;
  const cyrillic = listError(c.cyrillic_countries ?? [], "countries");
  if (cyrillic) return "Страны без проверки русских слов. " + cyrillic;
  const units = listError(c.unit_names, "names") || listError(c.unit_prefixes, "prefixes");
  if (units) return "Агрегаты. " + units;
  for (const group of c.part_groups) {
    const error = groupError(group);
    if (error) return (group.title.trim() || "Новая группа") + ". " + error;
  }
}

function ListField({ label, kind, values, onChange }: {
  label: string;
  kind: ListKind;
  values: string[];
  onChange: (values: string[]) => void;
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  const [query, setQuery] = useState("");
  const names = kind === "names";
  const term = query.trim().toUpperCase();
  const matches = term && values.some(v => v.toUpperCase().includes(term));
  function findNext() {
    const field = input.current;
    if (!field || !term) return;
    const text = field.value.toUpperCase();
    let at = text.indexOf(term, field.selectionEnd);
    if (at < 0) at = text.indexOf(term);
    if (at < 0) return;
    field.focus();
    field.setSelectionRange(at, at + term.length);
    const line = text.slice(0, at).split("\n").length - 1;
    field.scrollTop = line * parseFloat(getComputedStyle(field).lineHeight) - field.clientHeight / 2;
  }
  return <div className="market-list">
    <Textarea ref={input} label={label} spellCheck={false} rows={names ? 7 : 3}
      description={kind === "countries" ? "Две латинские буквы на страну. Разделяйте коды пробелами или запятыми."
        : names ? "По одному названию в строке. Знак * заменяет любую часть названия."
        : "Пять знаков на номер. Допустимы латинские буквы, цифры и точка. Разделяйте пробелами."}
      defaultValue={values.join(names ? "\n" : " ")}
      onChange={e => onChange(parseList(e.currentTarget.value, kind))}
      error={listError(values, kind)} />
    {names && values.length > 20 && <div className="market-search">
      <TextInput size="xs" type="search" aria-label={"Поиск в списке «" + label + "»"}
        placeholder="Найти название" value={query} onChange={e => setQuery(e.currentTarget.value)}
        onKeyDown={e => { if (e.key === "Enter") findNext(); }} />
      <Button size="xs" variant="subtle" disabled={!matches} onClick={findNext}>
        {term && !matches ? "Нет совпадений" : "Найти далее"}
      </Button>
    </div>}
  </div>;
}

export function MarketSettings({ config: c, change }: {
  config: MarketConfig;
  change: <K extends keyof MarketConfig>(key: K, value: MarketConfig[K]) => void;
}) {
  const [added, setAdded] = useState("");
  function addGroup() {
    let n = 1;
    while (c.part_groups.some(g => g.key === "custom_" + n)) n++;
    const key = "custom_" + n;
    setAdded(key);
    change("part_groups", [...c.part_groups,
      { key, title: "", kind: "rhd", enabled: true, names: [], prefixes: [] }]);
  }
  return <details className="market-settings">
    <summary>Рынки и агрегаты</summary>
    <div className="market-fields">
      <Checkbox label="Предупреждать о различии рынков в ответах"
        checked={c.market_enabled} onChange={e => change("market_enabled", e.currentTarget.checked)} />
      <Checkbox label="Предупреждать о различии рынков в заказах"
        description="Предупреждения начнут действовать после первой сверки с 1С. Только для новых заказов. Отправляет менеджер."
        checked={c.order_warnings_enabled} onChange={e => change("order_warnings_enabled", e.currentTarget.checked)} />
      <ListField label="Страны с левосторонним движением" kind="countries"
        values={c.rhd_countries} onChange={v => change("rhd_countries", v)} />
      <ListField label="Страны без проверки русских слов по телефону" kind="countries"
        values={c.cyrillic_countries ?? []} onChange={v => change("cyrillic_countries", v)} />
      <p className="muted">
        Группы деталей определяют, кому показывать предупреждение. «Рынок» действует для всех стран,
        «Правый руль» учитывает страну и слова клиента. Начало номера используется, только если номера нет в каталоге.
      </p>
      <div>
        {c.part_groups.map(group => {
          const update = (patch: Partial<Group>) =>
            change("part_groups", c.part_groups.map(g => g.key === group.key ? { ...g, ...patch } : g));
          const error = groupError(group);
          return <details key={group.key} open={group.key === added}>
            <summary>{group.title.trim() || "Новая группа"}
              <small>{group.enabled ? kinds.find(k => k.value === group.kind)?.label : "Выключена"}
                {" · Названий " + group.names.length + " · Начал " + group.prefixes.length}</small>
              {error && <span className="market-error">{error}</span>}
            </summary>
            <div className="market-fields">
              <div className="market-row">
                <TextInput label="Название группы" value={group.title} maxLength={100}
                  onChange={e => update({ title: e.currentTarget.value })} />
                <NativeSelect label="Вид предупреждения" data={kinds} value={group.kind}
                  onChange={e => update({ kind: e.currentTarget.value as Group["kind"] })} />
                <Checkbox label="Группа включена" checked={group.enabled}
                  onChange={e => update({ enabled: e.currentTarget.checked })} />
              </div>
              <ListField kind="names" label="Названия деталей в каталоге"
                values={group.names} onChange={names => update({ names })} />
              <ListField kind="prefixes" label="Начала номеров деталей"
                values={group.prefixes} onChange={prefixes => update({ prefixes })} />
              {group.key.startsWith("custom_") && <Button variant="subtle" color="red" size="xs"
                onClick={() => {
                  if (window.confirm("Удалить группу «" + (group.title.trim() || "Новая группа") + "»?"))
                    change("part_groups", c.part_groups.filter(g => g.key !== group.key));
                }}>Удалить группу</Button>}
            </div>
          </details>;
        })}
        <Button size="xs" variant="default" disabled={c.part_groups.length >= 40}
          onClick={addGroup}>Добавить группу</Button>
      </div>
      <details>
        <summary>Двигатели, шорт-блоки и коробки передач
          <small>Названий {c.unit_names.length} · Начал {c.unit_prefixes.length}</small>
        </summary>
        <div className="market-fields">
          <ListField kind="names" label="Названия агрегатов в каталоге"
            values={c.unit_names} onChange={v => change("unit_names", v)} />
          <ListField kind="prefixes" label="Начала номеров агрегатов"
            values={c.unit_prefixes} onChange={v => change("unit_prefixes", v)} />
        </div>
      </details>
      <details>
        <summary>Вопросы клиента о заказе</summary>
        <div className="market-fields">
          <FieldGroup grow align="flex-start">
            {terms.map(([key, label]) => <TextInput key={key} type="number" label={label}
              min={1} max={365} step={1} value={Number.isFinite(c[key]) ? c[key] : ""}
              onChange={e => change(key, e.currentTarget.valueAsNumber)}
              error={invalidDays(c[key]) && "Укажите целое число от 1 до 365."} />)}
          </FieldGroup>
          <Checkbox.Group label="Разрешённые статусы в 1С"
            description="Выберите только статусы, которые означают оплаченный заказ в работе. «Упакован» и «Готов к отправке» проверяются отдельно."
            value={c.order_work_statuses} onChange={v => change("order_work_statuses", v)}>
            <FieldGroup mt="xs">
              {workStatuses.map(status => <Checkbox key={status} label={status} value={status} />)}
            </FieldGroup>
          </Checkbox.Group>
          <Checkbox label="Готовить ответ о неотправленном заказе по данным 1С"
            description="Включите после утверждения списка владельцем. Список можно сохранить заранее. Ответ T19 по трек-номеру настраивается отдельно."
            checked={c.order_status_enabled} disabled={!c.order_status_enabled && !c.order_work_statuses.length}
            onChange={e => change("order_status_enabled", e.currentTarget.checked)} />
        </div>
      </details>
    </div>
  </details>;
}
