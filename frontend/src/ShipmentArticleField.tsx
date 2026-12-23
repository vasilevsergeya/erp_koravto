import { Combobox, Loader, Text, TextInput, useCombobox } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";

export type ShipmentProduct = {
  part: string;
  kind: string;
  description: string;
  grams: number;
  hs: string;
  origin: string;
  cents: number;
};

type Matches = { items: ShipmentProduct[]; more: boolean };
const label = ({ part, kind }: ShipmentProduct) => `${part} (${kind})`;
const searchable = (value: string) => value.trim().length >= 6;

export function ShipmentArticleField({ index, part, onChange, onSelect, error }: {
  index: number;
  part: string;
  onChange: (part: string) => void;
  onSelect: (product: ShipmentProduct) => void;
  error: string | false;
}) {
  const box = useCombobox({ onDropdownClose: () => box.resetSelectedOption() });
  const open = () => { if (searchable(part)) box.openDropdown(); };
  const term = box.dropdownOpened && searchable(part) ? part.trim().toUpperCase() : "";
  const [delayed] = useDebouncedValue(term, 250);
  const ready = !!term && term === delayed;
  const lookup = useQuery({
    queryKey: ["shipment-items", delayed],
    queryFn: () => api<Matches>("/api/nomenclature/shipment-items?q=" + encodeURIComponent(delayed)),
    enabled: ready, staleTime: 60_000, retry: false, refetchOnWindowFocus: false,
  });
  // Never offer results from the previous prefix while the user is still typing.
  const matches = ready && lookup.isSuccess ? lookup.data.items : [];
  return <Combobox store={box} position="bottom-start" width="min(380px, 92vw)"
    withinPortal zIndex={1300} middlewares={{ flip: true, shift: { padding: 8 } }}
    onOptionSubmit={value => {
      const product = matches.find(item => label(item) === value);
      if (product) onSelect(product);
      box.closeDropdown();
    }}>
    <Combobox.Target withKeyboardNavigation={searchable(part)} withExpandedAttribute>
      <TextInput autoFocus size="xs" aria-label={`Артикул позиции ${index + 1}`}
        placeholder="Артикул" title="Поиск по артикулу от 6 символов"
        autoComplete="off" maxLength={70} value={part} error={error}
        onFocus={open} onClick={open} onBlur={() => box.closeDropdown()}
        onChange={event => {
          const value = event.currentTarget.value;
          box.resetSelectedOption();
          if (searchable(value)) box.openDropdown();
          else box.closeDropdown();
          onChange(value);
        }} />
    </Combobox.Target>
    <Combobox.Dropdown hidden={!term} style={{ overflowWrap: "anywhere" }}>
      <Combobox.Options key={term} mah="min(270px, 34vh)" style={{ overflowY: "auto" }}>
        {!ready || lookup.isPending ? <Combobox.Empty><Loader size="xs" /> Ищем товары…</Combobox.Empty>
          : lookup.isError ? <Combobox.Empty>Каталог недоступен. Заполните строку вручную.</Combobox.Empty>
          : !matches.length ? <Combobox.Empty>Ничего не найдено. Проверьте артикул или заполните строку вручную.</Combobox.Empty>
          : matches.map(item => (
            <Combobox.Option key={label(item)} value={label(item)}>
              <strong>{label(item)}</strong>
              {item.description && <Text component="div" size="xs">{item.description}</Text>}
            </Combobox.Option>
          ))}
      </Combobox.Options>
      {!!matches.length && lookup.data?.more && <Combobox.Footer>
        Показаны первые {matches.length} вариантов. Уточните артикул.
      </Combobox.Footer>}
    </Combobox.Dropdown>
  </Combobox>;
}
