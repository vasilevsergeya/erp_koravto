// Run from frontend after npm run build. All requests are intercepted.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

const invoice = {
  id: "00000000-0000-4000-8000-000000000123",
  number: "INV-007", channel: "Test", date: "2026-01-03", client: "Test", status: "Заказ принят",
  procurement: { status: "Частично распределён", total: 12, free: 9, received: 3, reserved: 0, sent: 0 },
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
  const errors = [], picks = [], saves = [], searches = [], actions = [];
  let doc;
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
        if (saves.length === 1) return send({ detail: "Проверка сохранения" }, 409);
        doc = { ...saves.at(-1), id: 8, version: 1, stage: "draft",
          lines: [{ ...item(a), id: 1, asked: 3, promised: 0, refused: 0, received: 0 }] };
        return send({ id: 8 });
      }
      if (p === "/api/procurement/requests/8") return send(doc);
      if (p === "/api/procurement/requests/8/sent" || p === "/api/procurement/requests/8/sync") {
        actions.push(p.split("/").pop());
        doc.stage = "sent";
        doc.version = 2;
        doc.status_updates = [{ number: invoice.number, state: actions.length === 1 ? "failed" : "synced",
          error: actions.length === 1 ? "Нет связи с 1С" : "" }];
        return send({ id: 8 });
      }
      if (p === "/api/procurement/orders") {
        const query = Object.fromEntries(searchParams);
        searches.push(query);
        const types = vendors[Number(query.supplier_id) - 1]?.onec.product_types || [];
        if (![a, b, c].some(type => types.includes(type))) return send({ total: 0, orders: [] });
        if (!["default", "reorder"].includes(query.status)) {
          return send({ total: 7, orders: [{ ...invoice,
            status: query.status === "all" ? "Все" : query.status,
            number: invoice.number + "-" + query.page }] });
        }
        const retry = { ...invoice, status: "Ждем товары",
          procurement: { status: "Нужна дозакупка", total: 4, free: 1, received: 0, reserved: 0, sent: 3 } };
        if (query.status === "reorder") return send({ total: 1, orders: [retry] });
        return send({ total: 7, orders: searchParams.get("page") === "1"
          ? [retry, { ...invoice, id: "another-id", number: "INV-008" }]
          : [{ ...invoice, number: "INV-007-2" }] });
      }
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
    const filter = page.getByLabel("Статус заказа в подборе");
    const list = page.locator(".pr-invoices");
    await list.getByText(/Закупка · Частично распределён/).waitFor();
    assert.equal(await filter.inputValue(), "default");
    assert.equal(searches.at(-1).supplier_id, "1");
    assert.equal(searches.at(-1).exclude, "0");
    assert.equal(searches.at(-1).status, "default");
    assert.match(await list.locator("button").first().innerText(), /Нужна дозакупка/);
    await list.locator("button[data-reorder]").click();
    await visible("PART-AAA");
    await filter.selectOption("reorder");
    await list.getByText(/Закупка · Частично распределён/).waitFor({ state: "hidden" });
    await list.getByText(/Закупка · Нужна дозакупка/).waitFor();
    assert.equal(searches.at(-1).status, "reorder");
    await filter.selectOption("default");
    await list.getByText(/Закупка · Частично распределён/).waitFor();
    await text("Далее").click();
    await list.getByText(/INV-007-2/).waitFor();
    await filter.selectOption("Ждем товары");
    await list.getByText(/Ждем товары/).waitFor();
    assert.equal(searches.at(-1).page, "1");
    await page.getByLabel("Заказ или клиент").fill("007");
    await Promise.all([page.waitForResponse(r => r.url().includes("q=007")), text("Найти в 1С").click()]);
    await filter.selectOption("Частично получен");
    await list.getByText(/Частично получен/).waitFor();
    assert.equal(searches.at(-1).q, "007");
    await filter.selectOption("");
    await list.getByText(/· Все$/).waitFor();
    assert.equal(searches.at(-1).status, "all");
    await filter.selectOption("Заказ принят");
    await list.getByText(/Заказ принят/).waitFor();
    assert.equal(searches.at(-1).status, "Заказ принят");
    assert.ok(searches.every(query => query.supplier_id === "1"));
    assert.equal(await list.locator("[data-reorder]").count(), 0);
    await page.locator(".pr-invoices button").first().click();
    await visible("PART-AAA");
    await visible("PART-CCC");
    assert.equal(await text("PART-BBB").count(), 0);
    await text("Весь доступный остаток").click();
    await visible("Выбрано · 2");
    const supplier = page.locator(".pr-fields select").first();
    await text("Далее").click();
    await list.getByText(/INV-007-2/).waitFor();
    await supplier.selectOption("2");
    await list.getByText(/INV-007-1/).waitFor();
    assert.equal(searches.at(-1).supplier_id, "2");
    assert.equal(searches.at(-1).page, "1");
    assert.equal(searches.at(-1).q, "007");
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
    await page.getByText(/нет заказов с доступными позициями/).waitFor();
    assert.equal(await list.locator("button").count(), 0);
    assert.equal(searches.at(-1).supplier_id, "5");
    assert.ok(!searches.some(query => ["3", "4"].includes(query.supplier_id)));
    assert.equal(await text("PART-BBB").count(), 0);
    vendors[4].onec.product_types = [a];
    await text("Обновить из 1С").click();
    await visible("PART-AAA");
    await list.getByText(/INV-007-1/).waitFor();
    assert.equal(await text("PART-BBB").count(), 0);
    assert.ok(!picks.includes(3) && !picks.includes(4));
    await text("Весь доступный остаток").click();
    await filter.selectOption("Частично получен");
    await visible("Выбрано · 1");
    await text("Сохранить черновик").click();
    await text("Отметить отправку").click();
    await page.getByText(/Нет связи с 1С/).waitFor();
    await text("Повторить синхронизацию с 1С").click();
    await page.getByText(/Переход в «Ждём товары» подтверждён/).waitFor();
    assert.deepEqual(actions, ["sent", "sync"]);
    assert.deepEqual(errors, []);
    console.log("OK: reorders and accepted orders, type search, filter, bulk pick, change, save, empty, legacy, no matches, refresh");
  } catch (error) {
    console.error(errors, picks, (await page.locator("body").innerText()).slice(-800));
    throw error;
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
