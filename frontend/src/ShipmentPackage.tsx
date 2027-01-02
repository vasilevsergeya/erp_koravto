import { Alert, NativeSelect, TextInput } from "@mantine/core";

export type Packaging = { code: string; name: string; sizes: string };
export type PackageCatalog = { packaging_types: Packaging[]; packaging_type: string; tracking_package_write?: boolean };
type Measurements = { gross: number; length: number; width: number; height: number };
export type Packing = Measurements & { packaging_type: string };
type Context = "quote" | "ems" | "fedex";

// Keep the package draft local to the open order. Never mix the packaging
// code into the carrier parcel or send other invoice fields to the rate API.
export function packageValue({ gross, length, width, height }: Measurements, packaging_type: string): Packing {
  return { packaging_type, gross, length, width, height };
}

export function applyPackage<T extends PackageCatalog & { parcel: Measurements }>(invoice: T, draft?: Packing): T {
  if (!draft) return invoice;
  const { packaging_type, ...measurements } = draft;
  return { ...invoice, packaging_type, parcel: { ...invoice.parcel, ...measurements } };
}

const sides = [["length", "Длина"], ["width", "Ширина"], ["height", "Высота"]] as const;
const valid = (value: number, max: number) => Number.isInteger(value) && value >= 1 && value <= max;

export function checkPackage(value: Packing, types: Packaging[], context: Context) {
  const selected = types?.find(type => type.code === value.packaging_type && type.code !== "UNSUPPORTED");
  const branded = !!selected && selected.code !== "YOUR_PACKAGING";
  const optional = branded && context !== "ems";
  const empty = sides.every(([key]) => value[key] === 0);
  const grossError = !valid(value.gross, 9_999_999);
  const invalidSide = (key: typeof sides[number][0]) => !(optional && empty) && !valid(value[key], 9999);
  const error = !selected ? "Выберите тип упаковки."
    : grossError ? "Укажите вес брутто в целых граммах от 1 до 9 999 999."
    : sides.some(([key]) => invalidSide(key))
      ? "Укажите три размера в целых сантиметрах от 1 до 9 999" + (optional ? " или очистите все три поля." : ".")
      : "";
  return { selected, branded, grossError, invalidSide, error };
}

export function packageSummary(parcel: Measurements, catalog: PackageCatalog) {
  const type = catalog.packaging_types.find(t => t.code === catalog.packaging_type);
  const dimensions = parcel.length ? [parcel.length, parcel.width, parcel.height].join(" × ") + " см"
    : "размеры в 1С останутся прежними";
  return [type?.name, parcel.gross + " г", dimensions].join(" · ");
}

export function PackageNotice({ invoice }: { invoice: PackageCatalog }) {
  return invoice.tracking_package_write === false
    ? <Alert color="orange">1С не подтвердила приём параметров посылки. Если изменить их, трек и упаковка
        останутся в очереди до обновления расширения «Коравто».</Alert>
    : <div>ERP запишет параметры посылки в 1С вместе с трек-номером.</div>;
}

export function PackageFields({ value, types, change, context, disabled, demo }: {
  value: Packing; types: Packaging[]; change: (value: Packing) => void; context: Context; disabled?: boolean; demo?: boolean;
}) {
  const { selected, branded, grossError, invalidSide, error } = checkPackage(value, types, context);
  return <>
    <div className="package-fields">
      {!demo && <NativeSelect label="Тип упаковки" size="xs" value={selected?.code ?? ""} disabled={disabled}
        error={!selected} onChange={e => change({ ...value, packaging_type: e.currentTarget.value })}>
        {!selected && <option value="" disabled>Выберите упаковку</option>}
        {types?.map(({ code, name }) => <option key={code} value={code}>{name}</option>)}
      </NativeSelect>}
      <TextInput label="Вес брутто, г" size="xs" inputMode="numeric" type="number" min={1} max={9999999}
        value={value.gross || ""} disabled={disabled} readOnly={demo} error={grossError}
        onChange={e => change({ ...value, gross: Number(e.currentTarget.value) })} />
      {sides.map(([key, title]) =>
        <TextInput key={key} size="xs" inputMode="numeric" type="number" min={1} max={9999} label={title + ", см"}
          value={value[key] || ""} disabled={disabled} readOnly={demo} error={invalidSide(key)}
          onChange={e => change({ ...value, [key]: Number(e.currentTarget.value) })} />)}
    </div>
    {!demo && error && <div className="package-error" role="alert">{error}</div>}
    {branded && <div className="package-info">
      {selected?.sizes && <div>Внутренние размеры FedEx · {selected.sizes}</div>}
      {context === "fedex" ? "FedEx получит тип и вес. Размеры нужны для 1С."
        : context === "quote" ? "Без размеров доступны только тарифы FedEx."
        : "Тип упаковки нужен для 1С. Korea Post получит вес и размеры."}
    </div>}
  </>;
}
