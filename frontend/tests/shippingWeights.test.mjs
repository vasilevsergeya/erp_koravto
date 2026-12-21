import assert from "node:assert/strict";
import { test } from "node:test";
import { fitWeights } from "../src/shippingWeights.ts";

const fit = (grams, gross) => fitWeights(grams.map((grams, i) => ({ grams, qty: i + 1 })), gross);

test("scale line totals, preserve order and allocate rounding grams deterministically", () => {
  assert.deepEqual(fit([100, 300], 800), [200, 600]);
  assert.deepEqual(fit([200, 100, 100], 101), [51, 25, 25]);
  assert.deepEqual(fit([50, 50, 50], 101), [34, 34, 33]);
  assert.deepEqual(fit([1, 1, 900], 7), [1, 1, 5]);
  assert.deepEqual(fit([1, 5000], 2), [1, 1]);
  assert.deepEqual(fit([490, 310], 800), [490, 310]);
});

test("distribute only the available balance by quantity when line weights are missing", () => {
  assert.deepEqual(fit([400, 0, 0], 900), [400, 200, 300]);
  assert.deepEqual(fit([0, 0, 0], 600), [100, 200, 300]);
  assert.equal(fit([400, 0, 0], 401), undefined);
  assert.equal(fit([1, 1], 1), undefined);
  assert.equal(fit([20], 0), undefined);
  assert.equal(fit([], 100), undefined);
});

test("all allowed row counts give positive integer grams and an exact total", () => {
  for (let n = 1; n <= 30; n++) {
    const weights = Array.from({ length: n }, (_, i) => i % 2 ? 9999999 : i + 1);
    for (const gross of [n, n + 1, 750, 9999999]) {
      const values = fit(weights, gross);
      assert.ok(values.every(x => Number.isInteger(x) && x > 0));
      assert.equal(values.reduce((acc, x) => acc + x, 0), gross);
    }
  }
});
