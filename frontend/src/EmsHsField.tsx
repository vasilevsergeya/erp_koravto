import { useEffect, useRef } from "react";
import { Combobox, Loader, TextInput, useCombobox } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";

type Match = { code: string; names: string[] };

function commonDigits(value: string, code: string) {
  let n = 0;
  while (n < value.length && value[n] === code[n]) n++;
  return n;
}

export function EmsHsField({ index, hs, onChange, error, rejected, focus, onFocused }: {
  index: number;
  hs: string;
  onChange: (value: string) => void;
  error: string | false;
  rejected?: Set<string>;
  focus: boolean;
  onFocused?: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const box = useCombobox({ onDropdownClose: () => box.resetSelectedOption() });
  const denied = rejected?.has(hs);
  const term = hs || rejected?.values().next().value || "";
  const heading = /^[0-9]{4,10}$/.test(term) ? term.slice(0, 4) : "";
  const [delayed] = useDebouncedValue(box.dropdownOpened ? heading : "", 250);
  const enabled = !!heading && delayed === heading && box.dropdownOpened;
  const lookup = useQuery({
    queryKey: ["ems-hs", heading],
    queryFn: () => api<Match[]>("/api/ems/hs-codes/" + heading),
    enabled, staleTime: 30 * 60_000, retry: false, refetchOnWindowFocus: false,
  });
  const matches = (lookup.data ?? []).filter(m => !rejected?.has(m.code))
    .sort((a, b) => commonDigits(term, b.code) - commonDigits(term, a.code)
      || b.code.length - a.code.length);
  const split = term.length > 4 ? matches.findIndex(m => !m.code.startsWith(term)) : -1;
  useEffect(() => {
    if (!focus || !input.current) return;
    input.current.scrollIntoView({ block: "center", inline: "nearest" });
    input.current.focus({ preventScroll: true });
    input.current.select();
    onFocused?.();
  }, [focus, onFocused]);
  const options = (rows: Match[]) => rows.map(({ code, names }) => (
    <Combobox.Option key={code} value={code}>
      <strong>{code}</strong>
      {names.length > 0 && <span className="ems-hs-names">{names.join(" · ")}</span>}
    </Combobox.Option>
  ));
  return <Combobox store={box} position="bottom-start" width="min(380px, 92vw)"
    withinPortal zIndex={1300} middlewares={{ flip: true, shift: { padding: 8 } }}
    onOptionSubmit={value => {
      onChange(value);
      box.closeDropdown();
    }}>
    <Combobox.Target>
      <TextInput ref={input} size="xs" aria-label={`HS-код позиции ${index + 1}`}
        inputMode="numeric" autoComplete="off" placeholder="6–10 цифр" value={hs}
        description={denied ? "Был отказ EMS" : undefined} error={error}
        onFocus={() => box.openDropdown()} onClick={() => box.openDropdown()}
        onBlur={() => box.closeDropdown()}
        onChange={event => {
          box.resetSelectedOption();
          box.openDropdown();
          onChange(event.currentTarget.value.trim());
        }} />
    </Combobox.Target>
    <Combobox.Dropdown className="ems-hs-menu">
      <Combobox.Header>Справочник Korea Post{heading && " · " + heading}</Combobox.Header>
      <Combobox.Options key={term} mah="min(270px, 34vh)" style={{ overflowY: "auto" }}>
        {!heading ? <Combobox.Empty>Введите первые 4 цифры HS-кода.</Combobox.Empty>
          : !enabled || lookup.isPending ? <Combobox.Empty><Loader size="xs" /> Ищем коды…</Combobox.Empty>
          : lookup.isError ? <Combobox.Empty>Справочник недоступен. Можно ввести код вручную.</Combobox.Empty>
          : !matches.length ? <Combobox.Empty>Нет подходящих кодов. Проверьте первые 4 цифры.</Combobox.Empty>
          : <>
            {options(split < 0 ? matches : matches.slice(0, split))}
            {split >= 0 && <Combobox.Group label={"Другие коды группы " + heading}>
              {options(matches.slice(split))}
            </Combobox.Group>}
          </>}
      </Combobox.Options>
      {!!matches.length && enabled && <Combobox.Footer>
        Сверьте описание товара. Выберите код или введите его вручную.
      </Combobox.Footer>}
    </Combobox.Dropdown>
  </Combobox>;
}
