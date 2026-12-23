import assert from "node:assert/strict";
import { test } from "node:test";
import {
  adjustmentText, fitCustoms, fittedUnit, formatUnit, lineCents, MAX_LINE_CENTS, parseCents, resizeLine, validUnit,
} from "../src/customs.ts";

const fit = (amounts, target, quantities = []) =>
  fitCustoms(amounts.map((cents, i) => ({ cents, qty: quantities[i] ?? 1 })), target);

test("manual price entry accepts comma or point and rounds only after multiplication", () => {
  assert.equal(parseCents(" 12,59 "), 1259);
  assert.equal(parseCents(".1"), 10);
  assert.equal(parseCents("100"), 10000);
  assert.equal(parseCents("0.105"), undefined);
  assert.equal(lineCents("12.34", 3), 3702);
  assert.equal(lineCents("0,105", 3), 32);
  assert.equal(lineCents("0.333333", 3), 100);
  assert.equal(lineCents("0.1", 1), 10);
  assert.equal(lineCents("9999999.99", 1), MAX_LINE_CENTS);
  assert.equal(lineCents("9999999.99", 2), undefined);
  assert.equal(lineCents("1", 0), undefined);
  for (const raw of ["", ".", "0.099999", "-1", "1e2", "1.2.3", "1,1234567", "NaN", "10000000"]) {
    assert.equal(validUnit(raw), false);
    assert.equal(lineCents(raw, 3), undefined);
  }
});

test("unit price matches six-place FedEx rounding and quantity edits use the exact line ratio", () => {
  assert.equal(formatUnit(100, 3), "0.333333");
  assert.equal(formatUnit(200, 3), "0.666667");
  assert.equal(formatUnit(257, 32), "0.080313");
  assert.equal(formatUnit(30, 3), "0.10");
  assert.equal(formatUnit(MAX_LINE_CENTS, 1), "9999999.99");
  assert.equal(resizeLine(100, 3, 5), 167);
  assert.equal(resizeLine(101, 2, 1), 51);
  assert.equal(resizeLine(MAX_LINE_CENTS, 9_999_999, 9_999_999), MAX_LINE_CENTS);
});

test("proportional fit uses line amounts but sends either sign of residue to the highest unit price", () => {
  const amounts = [800, 202, 209], quantities = [8, 1, 1];
  assert.deepEqual(fit(amounts, 2422, quantities).cents, [1600, 404, 418]);
  // The biggest line is the cheapest per piece. Only the third gets the difference.
  assert.deepEqual(fit(amounts, 500, quantities).cents, [328, 83, 89]);
  assert.deepEqual(fit(amounts, 455, quantities).cents, [304, 76, 75]);
  assert.deepEqual(fit([101, 101, 101], 100).cents, [34, 33, 33]);
  assert.deepEqual(fit([101, 101, 101], 101).cents, [33, 34, 34]);
  assert.deepEqual(fit([150], 100, [3]).cents, [100]);
});

test("fitted prices stay at two decimals with a separate signed line adjustment", () => {
  const [cents] = fit([40000], 13333, [4]).cents;
  assert.deepEqual(fittedUnit(cents, 4), { unit: 3333, adjustment: 1 });
  assert.deepEqual(fittedUnit(1765, 3), { unit: 588, adjustment: 1 });
  assert.deepEqual(fittedUnit(13334, 4), { unit: 3334, adjustment: -2 });
  assert.deepEqual(fittedUnit(1001, 3), { unit: 334, adjustment: -1 });
  assert.deepEqual(fittedUnit(13332, 4), { unit: 3333, adjustment: 0 });
  assert.equal(adjustmentText(1), "Поправка +0.01 USD");
  assert.equal(adjustmentText(-1), "Поправка −0.01 USD");
  assert.deepEqual(fit([200, 200], 50, [2, 1]).cents, [26, 24]);
  const result = fit([30, 30], 65, [3, 3]).cents;
  assert.deepEqual(result, [32, 33]);
  assert.deepEqual(fitCustoms(result.map(cents => ({ cents, qty: 3, fittedPrice: true })), 65).cents, result);
});

test("freeze underpriced lines and rescale the rest without breaching the per-unit floor", () => {
  assert.deepEqual(fit([10, 100, 1000], 130, [1, 2, 1]).cents, [10, 20, 100]);
  assert.deepEqual(fit([0, 0, 12], 61, [2, 3, 1]).cents, [20, 30, 11]);
  assert.deepEqual(fit([0, 0], 40, [1, 3]).cents, [10, 30]);
  assert.deepEqual(fit([100, 100, 100, 100], 42).cents.sort((a, b) => a - b), [10, 10, 11, 11]);
  assert.match(fit([10, 10], 39, [1, 3]).error, /0\.40 USD/);
  assert.ok(fit([0, 0], 99).error);
  assert.ok(fit([], 100).error);
  assert.ok(fit([100], 100, [0]).error);
  assert.ok(fit([100], 10.1).error);
  assert.ok(fit([100], MAX_LINE_CENTS + 1).error);
});

test("a near-half-cent product beyond the JS safe integer range stays exact", () => {
  assert.deepEqual(fit([999999994, 999999997], 666666664).cents, [333333331, 333333333]);
});

test("all allowed row counts give exact, stable fits with the same rows and no mutation", () => {
  for (let n = 1; n <= 30; n++) {
    const items = Array.from({ length: n }, (_, i) => Object.freeze({
      qty: i % 3 + 1, cents: 1000 + (i * 8017) % 5000,
    }));
    const lower = items.reduce((sum, row) => sum + 10 * row.qty, 0);
    for (const target of [lower, lower + 1, lower + Math.ceil(n / 2), lower + 2345, MAX_LINE_CENTS]) {
      const { cents } = fitCustoms(items, target);
      assert.equal(cents.length, n);
      assert.equal(cents.reduce((sum, value) => sum + value, 0), target);
      assert.ok(cents.every((value, i) => Number.isInteger(value) && value >= 10 * items[i].qty));
      const fitted = items.map((row, i) => ({ ...row, cents: cents[i] }));
      const highest = items.reduce((best, row) => row.cents / row.qty > best.cents / best.qty ? row : best);
      for (const [i, row] of fitted.entries()) {
        const { unit, adjustment } = fittedUnit(row.cents, row.qty);
        assert.equal(unit * row.qty + adjustment, row.cents);
        assert.match(formatUnit(unit, 1), /^\d+\.\d{2}$/);
        assert.ok(unit >= 10);
        if (adjustment) assert.equal(items[i], highest);
      }
      assert.deepEqual(fitCustoms(fitted, target).cents, cents);
    }
  }
});
