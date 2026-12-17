// Run from frontend after npm run build. All requests are intercepted.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

const invoice = {
  id: "00000000-0000-4000-8000-000000000123",
  number: "INV-007", channel: "Test", date: "2026-01-03", client: "Test", status: "Открыт",
};
const [a, b, c, other] = ["AAA", "BBB", "CCC", "DDD"].map((name, i) => ({ code: "0" + i, name }));
const vendors = [[a, c], [b], [], null, [other]].map((product_types, i) => ({
  id: i + 1, version: 1, name: "Vendor " + (i + 1), onec_id: "supplier-" + i,
  onec: { code: String(i + 1), product_types, phones: [], first_name: "", last_name: "", address1: "", notes: "" },
  details: { kind: "Primary", brand: "TEST", payments: 0, credits: 0, invoices: 0, refunds: 0 },
  requests: 0, received_value: 0, unpriced: 0,
}));
const item = ({ name, code }) => ({
  invoice: invoice.id, number: invoice.number, part: "PART-" + name, kind: name,
  type_code: code, name: "Test part", qty: 4, free: 3, reserved: 0, waiting: 0, received: 1,
  onec: 1, price: 100, pending: 0, declined: [], history: [],
});

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  page.setDefaultTimeout(6000);
  const errors = [], picks = [], saves = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("dialog", dialog => dialog.accept());
  try {
    await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    await page.route("**/*", async route => {
      const request = route.request();
      const {pathname: p, searchParams} = new URL(request.url());
      const send = (json, status = 200) => route.fulfill({ json, status });
      if (p === "/procurement/suppliers") return route.fulfill({ path: "dist/index.html", contentType: "text/html" });
      if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
      if (p.startsWith("/api/auth/")) return send({ id: "test", display_name: "Test", role: "manager", csrf_token: "mock" });
      if (p === "/api/me/language") return send({ language: "en" });
      if (p === "/api/procurement/suppliers/refresh") return send({ items: vendors, defaults: { buyer: "Test", phone: "000" } });
      if (p === "/api/procurement/requests") {
        if (request.method() === "GET") return send([]);
        saves.push(request.postDataJSON());
        return send({ detail: "Проверка сохранения" }, 409);
      }
      if (p === "/api/onec-orders") return send({ total: 1, orders: [invoice] });
      if (p === "/api/procurement/orders/" + invoice.id) {
        const id = Number(searchParams.get("supplier_id"));
        picks.push(id);
        const types = vendors[id - 1]?.onec.product_types || [];
        const lines = [a, b, c].filter(t => types.includes(t)).map(item);
        return send({ ...invoice, lines, excluded_count: 3 - lines.length });
      }
      return send({ items: [], total: 0, unread: 0 });
    });
    const text = s => page.getByText(s, { exact: true });
    const visible = s => text(s).waitFor({ state: "visible" });
    await page.goto("https://test.invalid/procurement/suppliers");
    await visible("AAA, CCC");
    await page.getByLabel("Поиск поставщика").fill("CCC");
    assert.equal(await page.locator(".pr-suppliers tbody tr").count(), 1);
    await text("Vendor 1").click();
    const types = page.getByRole("region", { name: "Типы номенклатуры" });
    await types.getByText("CCC", { exact: true }).waitFor();
    assert.deepEqual(await types.locator("li").allTextContents(), ["AAA", "CCC"]);
    await text("Условия закупки в ERP").click();
    const modal = page.getByRole("dialog");
    await modal.getByText("Типы номенклатуры").waitFor();
    assert.deepEqual(await modal.locator(".pr-vendor-types li").allTextContents(), ["AAA", "CCC"]);
    await modal.getByText("Отмена").click();
    await modal.waitFor({ state: "hidden" });
    vendors[0].onec.product_types = [];
    await types.getByText("Обновить из 1С").click();
    await types.getByText(/Не указаны в 1С/).waitFor();
    assert.equal(await types.locator("li").count(), 0);
    vendors[0].onec.product_types = [a, c];
    await types.getByText("Обновить из 1С").click();
    await types.getByText("CCC", { exact: true }).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    assert.ok(await types.evaluate(el => el.scrollWidth <= el.clientWidth));
    await page.setViewportSize({ width: 1280, height: 900 });
    await text("Новая заявка").click();
    await visible("Типы товаров · AAA, CCC");
    await page.locator(".pr-invoices button").first().click();
    await visible("PART-AAA");
    await visible("PART-CCC");
    assert.equal(await text("PART-BBB").count(), 0);
    await text("Весь доступный остаток").click();
    await visible("Выбрано · 2");
    const supplier = page.locator(".pr-fields select").first();
    await supplier.selectOption("2");
    await visible("PART-BBB");
    await visible("Выбрано · 0");
    assert.equal(await text("PART-AAA").count(), 0);
    await text("Весь доступный остаток").click();
    await text("Сохранить черновик").click();
    await visible("Проверка сохранения");
    assert.equal(saves[0].supplier_id, 2);
    assert.deepEqual(saves[0].lines, [{ invoice: invoice.id, part: "PART-BBB", kind: "BBB", asked: 3 }]);
    await supplier.selectOption("3");
    await page.locator(".pr-type-info").getByText(/заполните/).waitFor();
    assert.equal(await page.locator(".pr-invoices").count(), 0);
    assert.ok(await text("Сохранить черновик").isDisabled());
    await supplier.selectOption("4");
    await page.locator(".pr-type-info").getByText(/обновите расширение/).waitFor();
    await supplier.selectOption("5");
    await page.getByText(/нет товаров подходящих типов/).waitFor();
    vendors[4].onec.product_types = [a];
    await text("Обновить из 1С").click();
    await visible("PART-AAA");
    assert.equal(await text("PART-BBB").count(), 0);
    assert.ok(!picks.includes(3) && !picks.includes(4));
    assert.deepEqual(errors, []);
    console.log("OK: type search, filter, bulk pick, change, save, empty, legacy, no matches, refresh");
  } catch (error) {
    console.error(errors, picks, (await page.locator("body").innerText()).slice(-800));
    throw error;
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
