import { useState } from "react";
import { Alert, Button, Group, Loader, SegmentedControl } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import "./checkout-charts.css";

type Point = {
  date: string;
  count: number;
  totals: Record<string, string>;
  unpriced: number;
};
type Series = { points: Point[]; currencies: string[] };
const shortNumber = new Intl.NumberFormat("ru-RU", {
  notation: "compact",
  maximumFractionDigits: 1,
});
const number = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const shortDate = new Intl.DateTimeFormat("ru-RU", {
  day: "numeric",
  month: "short",
  year: "2-digit",
  timeZone: "UTC",
});
function label(key: string) {
  return shortDate.format(new Date(key + "T00:00:00Z"));
}

function Plot({
  points,
  title,
  currency,
  period,
}: {
  points: Point[];
  title: string;
  currency?: string;
  period: string;
}) {
  const [focus, setFocus] = useState<number | null>(null);
  const values = points.map((p) =>
    currency ? Number(p.totals[currency] || 0) : p.count,
  );
  const last = points.length - 1;
  const idx = Math.min(focus ?? last, last);
  const left = 46,
    right = 580,
    top = 12,
    bottom = 148,
    peak = Math.max(1, ...values);
  const x = (i: number) =>
    last ? left + ((right - left) * i) / last : (right + left) / 2;
  const y = (v: number) => bottom - ((bottom - top) * v) / peak;
  const coords = values
    .map((v, i) => x(i).toFixed(2) + "," + y(v).toFixed(2))
    .join(" ");
  const color = currency ? "#15766e" : "#345fac";
  const active = points[idx];
  const periodLabel =
    (period === "week" ? "Неделя с " : period === "month" ? "Месяц с " : "") +
    label(active.date);
  return (
    <figure className="checkout-plot">
      <figcaption>
        <strong>{title}</strong>
        <span>
          {periodLabel} ·{" "}
          <b>
            {number.format(values[idx])}
            {currency && " " + currency}
          </b>
        </span>
      </figcaption>
      <svg
        viewBox="0 0 600 180"
        tabIndex={0}
        role="img"
        aria-label={title + ". Стрелки влево и вправо для выбора периода."}
        onPointerMove={(e) => {
          const svg = e.currentTarget;
          const m = svg.getScreenCTM();
          if (!m) return;
          const pt = svg.createSVGPoint();
          pt.x = e.clientX;
          pt.y = e.clientY;
          const pos = pt.matrixTransform(m.inverse());
          setFocus(
            Math.max(
              0,
              Math.min(
                last,
                Math.round(((pos.x - left) * last) / (right - left)),
              ),
            ),
          );
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
            e.preventDefault();
            setFocus(
              Math.max(
                0,
                Math.min(last, idx + (e.key === "ArrowLeft" ? -1 : 1)),
              ),
            );
          }
        }}
      >
        {[0, 0.5, 1].map((f) => (
          <g key={f}>
            <line
              x1={left}
              x2={right}
              y1={y(f * peak)}
              y2={y(f * peak)}
              stroke="#dce3eb"
            />
            <text x={left - 5} y={y(f * peak) + 4} textAnchor="end">
              {shortNumber.format(f * peak)}
            </text>
          </g>
        ))}
        <polygon
          points={
            x(0) + "," + bottom + " " + coords + " " + x(last) + "," + bottom
          }
          fill={color}
          opacity=".09"
        />
        <polyline
          points={coords}
          stroke={color}
          strokeWidth="2"
          fill="none"
          vectorEffect="non-scaling-stroke"
        />
        <line
          x1={x(idx)}
          x2={x(idx)}
          y1={top}
          y2={bottom}
          stroke={color}
          strokeDasharray="3 4"
          opacity=".45"
        />
        <circle cx={x(idx)} cy={y(values[idx])} r="4" fill={color} />
        {Array.from(new Set([0, Math.round(last / 2), last])).map((i) => (
          <text
            key={i}
            x={x(i)}
            y="169"
            textAnchor={
              last === 0
                ? "middle"
                : i === 0
                  ? "start"
                  : i === last
                    ? "end"
                    : "middle"
            }
          >
            {label(points[i].date)}
          </text>
        ))}
      </svg>
    </figure>
  );
}

export function CheckoutCharts({ filters }: { filters: string }) {
  const [period, setPeriod] = useState("week");
  const q = useQuery({
    queryKey: ["checkout-chart", filters, period],
    queryFn: () =>
      api<Series>(`/api/shopify/checkouts/chart?${filters}&period=${period}`),
    refetchInterval: 60_000,
  });
  const unknown = q.data?.points.reduce((n, p) => n + p.unpriced, 0) || 0;
  return (
    <div className="checkout-charts">
      <Group justify="space-between" mb="sm">
        <h3>Динамика корзин</h3>
        <SegmentedControl
          aria-label="Шаг графика"
          size="xs"
          value={period}
          onChange={setPeriod}
          data={[
            { value: "day", label: "Дни" },
            { value: "week", label: "Недели" },
            { value: "month", label: "Месяцы" },
          ]}
        />
      </Group>
      {q.isPending && <Loader size="sm" />}
      {q.isError && (
        <Alert color="red">
          {q.error.message}{" "}
          <Button variant="subtle" onClick={() => void q.refetch()}>
            Повторить
          </Button>
        </Alert>
      )}
      {q.data &&
        (q.data.points.length ? (
          <>
            <div className="checkout-plots">
              <Plot
                key={filters + period}
                points={q.data.points}
                title="Количество корзин"
                period={period}
              />
              {q.data.currencies.map((c) => (
                <Plot
                  key={filters + period + c}
                  points={q.data.points}
                  title={"Сумма корзин, " + c}
                  currency={c}
                  period={period}
                />
              ))}
            </div>
            {unknown > 0 && (
              <small>
                Без известной суммы: {unknown}. Эти корзины учтены только в
                количестве.
              </small>
            )}
          </>
        ) : (
          <p>За выбранный период корзин нет.</p>
        ))}
    </div>
  );
}
