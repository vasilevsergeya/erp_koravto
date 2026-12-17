import { useState } from "react";
import { Loader, Select } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import { taskLabel as t } from "./task-i18n";

type Profile = {
  order_numbers?: string[];
  conversations?: {
    order_numbers: string[];
    onec?: { clients: { realizations: string[] }[] };
  }[];
};
type Invoice = {
  channel: string;
  number: string;
  date: string;
  client: string;
};

export function TaskOrderPicker({
  value,
  onChange,
  customerId,
  numbers,
  canReadOrders,
}: {
  value: string;
  onChange: (value: string) => void;
  customerId: string | null;
  numbers?: string[];
  canReadOrders: boolean;
}) {
  const [opened, setOpened] = useState(false);
  const [text, setText] = useState(value);
  const [term] = useDebouncedValue(text.trim(), 300);
  const profile = useQuery({
    queryKey: ["customer", customerId],
    queryFn: () => api<Profile>("/api/customers/" + customerId),
    enabled: !!customerId && opened,
  });
  const result = useQuery({
    queryKey: ["task-orders", canReadOrders, term],
    enabled: opened && term === text.trim(),
    staleTime: 30000,
    retry: false,
    queryFn: async () => {
      const q = encodeURIComponent(term);
      if (canReadOrders) {
        const data = await api<{ orders: Invoice[] }>(
          "/api/onec-orders?page=1&page_size=40&q=" + q,
        );
        return data.orders;
      }
      // Staff may use the CRM's known order numbers without opening the 1C register.
      return api<Invoice[]>("/api/task-order-numbers?q=" + q);
    },
  });
  const choices = new Map<string, string>();
  if (value) choices.set(value, value);
  const linked = [
    ...(numbers || []),
    ...(profile.data?.order_numbers || []),
    ...(profile.data?.conversations || []).flatMap((c) => [
      ...c.order_numbers,
      ...(c.onec?.clients.flatMap((account) => account.realizations) || []),
    ]),
  ];
  for (const n of linked) if (n) choices.set(n, n);
  for (const row of result.data ?? []) {
    const number = row.channel || row.number;
    if (number)
      choices.set(
        number,
        [
          number,
          row.channel && row.number !== number ? row.number : "",
          row.date?.slice(0, 10).split("-").reverse().join("."),
          row.client,
        ]
          .filter(Boolean)
          .join(" · "),
      );
  }
  return (
    <Select
      label={t("order")}
      placeholder="Поиск по номеру заказа"
      data={Array.from(choices.keys(), (n) => ({ value: n, label: n }))}
      renderOption={({ option }) => choices.get(option.value)}
      filter={({ options, search }) =>
        options.filter(
          (o) =>
            !("value" in o) ||
            choices
              .get(o.value)
              ?.toLowerCase()
              .includes(search.trim().toLowerCase()),
        )
      }
      searchable
      clearable
      searchValue={text}
      value={value || null}
      maxLength={100}
      onDropdownOpen={() => setOpened(true)}
      onDropdownClose={() => setOpened(false)}
      onSearchChange={setText}
      onChange={(v) => onChange(v || "")}
      rightSection={result.isFetching ? <Loader size="xs" /> : undefined}
      nothingFoundMessage={
        result.isFetching || term !== text.trim()
          ? "Поиск…"
          : "Заказы не найдены"
      }
      error={result.error?.message}
    />
  );
}
