// Run from frontend after npm run build. All requests are intercepted locally.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

const settings = "/api/settings/paypal/connection";
const journal = "/api/paypal/journal";
const order = { order_id: "00112233-0000-4000-8000-0123456789ab", order_number: "00НФ-000012" };
const row = {
  transaction_id: "EXAMPLETX00000001", subject: "", reference_id: "", event_code: "T0006", status: "S",
  occurred_at: "2026-01-02T18:45:00Z", updated_at: "2026-01-02T18:45:00Z", currency: "USD",
  direction: "income", gross: "100.00", fee: "-2.50", net: "97.50", invoice_id: "INV-001",
  payer_name: "Test User", payer_email: "buyer@example.test",
};
const dates = { date_from: "2026-01-01", date_to: "2026-01-31" };

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 980 } });
    page.setDefaultTimeout(7500);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    let role = "admin", complete = false, failCheck = true;
    const writes = [];
    const orderRequests = [];
    let lastQuery;
    await page.route("**/*", route => {
      const request = route.request();
      const {pathname: p, searchParams} = new URL(request.url());
      const send = json => route.fulfill({ json });
      if (request.isNavigationRequest()) return route.fulfill({ path: "dist/index.html", contentType: "text/html" });
      if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
      if (p.startsWith("/api/auth/")) return send({ id: role, display_name: "Test", role, csrf_token: "mock" });
      if (p === "/api/integrations/health") return send({ warnings: [] });
      if (p === "/api/integrations/events/failed") return send({ items: [], pending: 0, failed: 0 });
      if (p === "/api/settings/wazzup/status") return send({ events: [] });
      if (p === "/api/me/notifications") return send({ preferences: {} });
      if (p === "/api/notifications") return send({ items: [], total: 0, unread: 0 });
      if (p === "/api/ai/settings") return send(null);
      if (p.startsWith("/api/onec-orders") || p === "/api/ems/search") {
        orderRequests.push([request.method(), p]);
        if (p === "/api/onec-orders/" + order.order_id) return send({
          id: order.order_id, number: order.order_number, channel: "CHANNEL-123", date: row.occurred_at,
          client: "Test buyer", status: "Оплачен", amount: "100", currency: "USD", payment: row.transaction_id,
          recipient: {}, items: [], receipt_status: "ok", shipping: "0", discount: "0", extra: "0", refunded: "0",
        });
        return route.fulfill({ status: 404, json: { detail: "Unexpected order lookup" } });
      }
      if (p.includes("/paypal/") && request.method() !== "GET")
        writes.push([p, request.headers()["x-csrf-token"], request.postDataJSON()]);
      if (p === settings) return send({ configured: true, environment: "live", client_id_hint: "••••ABCD" });
      if (p === "/api/settings/paypal/check") {
        if (failCheck) return route.fulfill({status: 502, json: {detail: "Нет доступа к операциям"}});
        return send({ok: true});
      }
      if (p === "/api/paypal/sync") {
        complete = true;
        return send({ok: true, count: 51});
      }
      if (p === journal) {
        lastQuery = Object.fromEntries(searchParams);
        const items = lastQuery.page === "2" ? [{...row, ...order, transaction_id: "LAST-51"}] : [
          {...row, ...order, order_id: "invalid-id"},
          {...row, ...order, event_code: "T1110", status: "P", gross: "-8", fee: "0", net: "-8", direction: "expense"},
          {...row, event_code: "T1111", status: "D", gross: "8", net: "8", fee: "0"},
        ];
        return send({ configured: true, environment: "live", complete, error: null, synced_at: row.updated_at,
          orders_unavailable: !complete,
          items: lastQuery.q ? [] : items, total: lastQuery.q ? 0 : 51, currencies: ["USD", "EUR"],
          totals: lastQuery.q ? [] : [
            {currency: "USD", income: "108", expense: "8", fee: "-2.5", net: "97.5"},
            {currency: "EUR", income: "0", expense: "42", fee: "0", net: "-42"},
          ],
        });
      }
      return send([]);
    });
    const label = name => page.getByLabel(name, { exact: true });
    const button = name => page.getByRole("button", { name, exact: true });
    const text = value => page.getByText(value).first().waitFor();
    await page.goto("http://localhost/finance/paypal");
    await text("Период загружен не полностью");
    await text("Не удалось получить все номера заказов из 1С");
    assert.equal(await page.locator(".paypal-scroll .oc-open").count(), 0);
    assert.equal(writes.length, 0);
    assert.equal((Date.parse(lastQuery.date_to) - Date.parse(lastQuery.date_from)) / 86400000, 29);
    await text(/03[.]01[.](20)?26, 03:45/);
    await text("Удержано · T1110");
    await text("Снято · T1111");
    assert.equal(await page.locator(".paypal-summary dl").count(), 2);
    assert.deepEqual(await page.locator(".paypal-summary dl").first().locator("dd").allTextContents(),
      ["USD", "108,00", "8,00", "-2,50", "+97,50"]);
    await label("С").fill(dates.date_from);
    await label("По").fill("2026-02-01");
    await text("Сократите период");
    assert(await button("Загрузить из PayPal").isDisabled());
    await label("По").fill(dates.date_to);
    await button("Загрузить из PayPal").click();
    await text("Получено операций");
    assert.deepEqual(writes.pop(), ["/api/paypal/sync", "mock", dates]);
    await button("Далее").click();
    await text("LAST-51");
    assert.deepEqual(orderRequests, []);
    const orderButton = button("Открыть заказ 1С " + order.order_number);
    assert.equal(await orderButton.innerText(), "Заказ 1С " + order.order_number);
    await orderButton.click();
    const drawer = page.getByRole("dialog");
    await drawer.getByText("Накладная 1С").waitFor();
    await drawer.getByText(order.order_number, {exact: true}).waitFor();
    await drawer.getByText("CHANNEL-123").waitFor();
    assert.deepEqual(orderRequests, [["GET", "/api/onec-orders/" + order.order_id]]);
    await button("К журналу PayPal").click();
    await drawer.waitFor({state: "hidden"});
    await text("LAST-51");
    assert.equal(await label("С").inputValue(), dates.date_from);
    assert.equal(await label("По").inputValue(), dates.date_to);
    assert.equal(lastQuery.page, "2");
    assert.equal(new URL(page.url()).pathname, "/finance/paypal");
    await label("Направление").selectOption("expense");
    await text("Удержано · T1110");
    await label("Валюта").selectOption("USD");
    await label("Поиск").fill("one & two");
    await text("По выбранным условиям операций нет");
    assert.deepEqual(lastQuery, { ...dates, page: "1", page_size: "50", direction: "expense", currency: "USD", q: "one & two" });
    await button("Сбросить").click();
    await text("Удержано · T1110");
    await page.setViewportSize({ width: 375, height: 740 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.getByRole("link", { name: "Настройки PayPal" }).click();
    await page.setViewportSize({ width: 1366, height: 980 });
    await text("Ключи сохранены");
    const panel = page.locator("#paypal");
    const save = panel.getByRole("button", { name: "Сохранить", exact: true });
    const check = panel.getByRole("button", { name: "Проверить подключение", exact: true });
    await check.click();
    await text("Нет доступа к операциям");
    failCheck = false;
    await check.click();
    await text("Подключение работает");
    await panel.getByLabel("Среда PayPal").selectOption("sandbox");
    await panel.getByLabel("Client Secret").fill("mock-replacement");
    assert(await save.isDisabled());
    assert(await check.isDisabled());
    await panel.getByLabel("Среда PayPal").selectOption("live");
    await save.click();
    await text("Подключение PayPal проверено. Данные сохранены.");
    assert.deepEqual(writes.pop(), [settings, "mock", {environment: "live", client_secret: "mock-replacement"}]);
    assert.equal(await panel.getByLabel("Client Secret").inputValue(), "");
    role = "manager";
    await page.goto("http://localhost/settings/paypal");
    await page.locator(".profile-settings").waitFor();
    assert.equal(await panel.count(), 0);
    assert.equal(await label("Финансы").count(), 0);
    assert.deepEqual(errors, []);
    console.log("OK: PayPal journal, KST, currencies, filters, sync, pagination, settings, roles");
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
