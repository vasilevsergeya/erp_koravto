import { useState } from "react";
import {
  Alert,
  Button,
  Loader,
  NativeSelect,
  SegmentedControl,
  TextInput,
} from "@mantine/core";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { api } from "./api";
import "./sales-report.css";

type Interval = "day" | "week" | "month";
type Range = { date_from: string; date_to: string };
type Channel = { id: string; name: string };
type Point = { amount: string; documents: number };
type Series = Point & {
  id: string;
  currency: string;
  points: Record<number, Point>;
};
type Report = {
  first_bucket: string;
  bucket_count: number;
  channels: Channel[];
  series: Series[];
};
const PAGE_SIZE = 31;
const iso = (day: Date) => day.toISOString().slice(0, 10);
const utc = (isoDay: string) => new Date(isoDay + "T00:00:00Z");
function initialRange(): Range {
  const end = new Intl.DateTimeFormat("sv-SE", {
    timeZone: "Asia/Seoul",
  }).format(new Date());
  const start = utc(end);
  start.setUTCDate(start.getUTCDate() - 29);
  return { date_from: iso(start), date_to: end };
}

function bucketDate(first: string, index: number, interval: Interval) {
  const day = utc(first);
  if (interval === "month") day.setUTCMonth(day.getUTCMonth() + index);
  else day.setUTCDate(day.getUTCDate() + index * (interval === "week" ? 7 : 1));
  return day;
}

function SalesChart({
  series,
  report,
  interval,
  range,
}: {
  series: Series;
  report: Report;
  interval: Interval;
  range: Range;
}) {
  const { t, i18n } = useTranslation();
  const [page, setPage] = useState(0);
  const [focus, setFocus] = useState<number | null>(null);
  const start = page * PAGE_SIZE;
  const length = Math.min(PAGE_SIZE, report.bucket_count - start);
  const locale = i18n.language;
  const money = new Intl.NumberFormat(locale, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const axis = new Intl.NumberFormat(locale, {
    notation: "compact",
    maximumFractionDigits: 1,
  });
  const dateLabel = new Intl.DateTimeFormat(locale, {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
  const fullDate = new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeZone: "UTC",
  });
  const monthLabel = new Intl.DateTimeFormat(locale, {
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
  const unit = series.currency || t("salesCurrencyUnknown");
  const peak = Object.values(series.points).reduce(
    (max, p) => Math.max(max, Number(p.amount)),
    0,
  );
  const bars = Array.from({ length }, (_, n) => {
    const index = start + n;
    const day = bucketDate(report.first_bucket, index, interval);
    const end = bucketDate(report.first_bucket, index + 1, interval);
    end.setUTCDate(end.getUTCDate() - 1);
    const left = day < utc(range.date_from) ? utc(range.date_from) : day;
    const right = end > utc(range.date_to) ? utc(range.date_to) : end;
    const label =
      interval === "month" ? monthLabel.format(day) : dateLabel.format(left);
    const span =
      +left === +right
        ? fullDate.format(left)
        : fullDate.format(left) + " – " + fullDate.format(right);
    const point = series.points[index] || { amount: "0", documents: 0 };
    return { label, span, point, value: Number(point.amount) };
  });
  const active = focus === null ? undefined : bars[focus];
  function move(next: number) {
    setFocus(null);
    setPage(next);
  }
  return (
    <section className="sales-card" aria-label={t("salesTotal") + " · " + unit}>
      <div className="sales-card-head">
        <div>
          <small>{t("salesTotal")}</small>
          <h2>
            {money.format(Number(series.amount))} <span>{unit}</span>
          </h2>
        </div>
        <div className="sales-invoices">
          <small>{t("salesDocuments")}</small>
          <b>{series.documents.toLocaleString(locale)}</b>
        </div>
      </div>
      <div className="sales-plot">
        <div className="sales-scale" aria-hidden="true">
          <span>{axis.format(peak)}</span>
          <span>{axis.format(peak / 2)}</span>
          <span>0</span>
        </div>
        <div className="sales-scroll">
          <div
            className="sales-bars"
            style={{ minWidth: Math.max(140, length * 21) }}
          >
            {bars.map((bar, i) => (
              <div key={i} className="sales-column">
                <button
                  type="button"
                  className={focus === i ? "selected" : ""}
                  onFocus={() => setFocus(i)}
                  onPointerEnter={() => setFocus(i)}
                  onClick={() => setFocus(i)}
                  aria-label={
                    bar.span +
                    " · " +
                    money.format(bar.value) +
                    " " +
                    unit +
                    " · " +
                    t("salesDocuments") +
                    " " +
                    bar.point.documents
                  }
                >
                  <span
                    style={{
                      height: (peak ? (bar.value / peak) * 100 : 0) + "%",
                      minHeight: bar.value > 0 ? 2 : 0,
                    }}
                  />
                </button>
                <small>
                  {(i === 0 ||
                    i === length - 1 ||
                    (i % Math.ceil(length / 6) === 0 && i < length - 2)) &&
                    bar.label}
                </small>
              </div>
            ))}
          </div>
        </div>
      </div>
      <div className="sales-chart-foot">
        <span>
          {active
            ? active.span +
              " · " +
              money.format(active.value) +
              " " +
              unit +
              " · " +
              t("salesDocuments") +
              " " +
              active.point.documents
            : fullDate.format(utc(range.date_from)) +
              " – " +
              fullDate.format(utc(range.date_to))}
        </span>
        {report.bucket_count > PAGE_SIZE && (
          <div className="sales-pages">
            <button
              type="button"
              aria-label={t("salesPrevious")}
              disabled={!page}
              onClick={() => move(page - 1)}
            >
              <ChevronLeft size={17} />
            </button>
            <span>
              {page + 1} / {Math.ceil(report.bucket_count / PAGE_SIZE)}
            </span>
            <button
              type="button"
              aria-label={t("salesNext")}
              disabled={start + length >= report.bucket_count}
              onClick={() => move(page + 1)}
            >
              <ChevronRight size={17} />
            </button>
          </div>
        )}
      </div>
    </section>
  );
}

export function SalesReport() {
  const { t } = useTranslation();
  const [range, setRange] = useState(initialRange);
  const [draft, setDraft] = useState(range);
  const [selected, setSelected] = useState<Channel>({ id: "", name: "" });
  const [interval, setInterval] = useState<Interval>("day");
  const valid = Boolean(
    draft.date_from && draft.date_to && draft.date_from <= draft.date_to,
  );
  const params = new URLSearchParams({ ...range, interval });
  if (selected.id) params.set("channel", selected.id);
  const key = params.toString();
  const query = useQuery({
    queryKey: ["sales-report", key],
    queryFn: () => api<Report>("/api/reports/sales?" + key),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });
  const channels = query.data?.channels ?? [];
  const options =
    selected.id && !channels.some((c) => c.id === selected.id)
      ? [...channels, selected]
      : channels;
  return (
    <div className="sales-report">
      <form
        className="sales-filters"
        onSubmit={(e) => {
          e.preventDefault();
          if (!valid) return;
          if (
            draft.date_from === range.date_from &&
            draft.date_to === range.date_to
          )
            void query.refetch();
          else setRange({ ...draft });
        }}
      >
        <TextInput
          type="date"
          label={t("salesFrom")}
          required
          value={draft.date_from}
          max={draft.date_to || undefined}
          onChange={(e) => setDraft({ ...draft, date_from: e.target.value })}
        />
        <TextInput
          type="date"
          label={t("salesTo")}
          required
          value={draft.date_to}
          min={draft.date_from || undefined}
          onChange={(e) => setDraft({ ...draft, date_to: e.target.value })}
        />
        <NativeSelect
          label={t("salesChannel")}
          value={selected.id}
          data={[
            { value: "", label: t("salesAll") },
            ...options.map((c) => ({
              value: c.id,
              label: c.name || t("salesUnknown"),
            })),
          ]}
          onChange={(e) =>
            setSelected(
              options.find((c) => c.id === e.target.value) || {
                id: "",
                name: "",
              },
            )
          }
        />
        <Button type="submit" disabled={!valid}>
          {t("salesRun")}
        </Button>
      </form>
      {!valid && <Alert color="red">{t("salesInvalidRange")}</Alert>}
      <div className="sales-grain">
        <span>{t("salesGroup")}</span>
        <SegmentedControl
          aria-label={t("salesGroup")}
          value={interval}
          onChange={(value) => setInterval(value as Interval)}
          data={[
            { value: "day", label: t("salesDays") },
            { value: "week", label: t("salesWeeks") },
            { value: "month", label: t("salesMonths") },
          ]}
        />
      </div>
      {query.isError ? (
        <Alert color="red">
          {query.error.message}{" "}
          <Button
            size="compact-xs"
            variant="subtle"
            onClick={() => void query.refetch()}
          >
            {t("retry")}
          </Button>
        </Alert>
      ) : !query.data || query.isPlaceholderData ? (
        <Loader size="sm" />
      ) : query.data.series.length === 0 ? (
        <div className="sales-empty">{t("salesEmpty")}</div>
      ) : (
        query.data.series.map((s) => (
          <SalesChart
            key={key + s.id}
            series={s}
            report={query.data!}
            interval={interval}
            range={range}
          />
        ))
      )}
    </div>
  );
}
