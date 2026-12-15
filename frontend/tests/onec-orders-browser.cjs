// Run from frontend after npm run build. All requests are intercepted.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");

const rows = Array.from({ length: 60 }, (_, i) => ({
  id: "00000000-0000-4000-8000-" + String(i + 100).padStart(12, "0"),
  number: "INV-" + (1000 + i), channel: "WEB-" + (i % 25),
  date: "2026-01-15T08:30:00", amount: "123.45", client: "Test buyer " + i,
  client_code: "CODE-" + i, currency_name: "USD", currency: "840",
  project: "Channel " + Math.floor(i / 25), country: "AU", country_name: "Австралия",
  status: "Готов к отправке",
}));
const recipient = { name: "Test Recipient", phone: "", email: "", city: "Sydney",
  street: "Example Street", postal: "2000", region: "NSW" };
const item = { part: "TEST-PART", description: "Test product", kind: "MOBS", kind_name: "",
  price: "100", amount: "100", qty: "1", hs: "1111", origin: "KR", weight_kg: "1.5" };

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  const page = await browser.newPage({ viewport: { width: 1366, height: 850 } });
  page.setDefaultTimeout(7500);
  const errors = [], emsCalls = [], documents = [];
  let failed = false;
  page.on("pageerror", e => errors.push(e.message));
  try {
    await page.route("**/*", async route => {
      const url = new URL(route.request().url()), p = url.pathname, q = url.searchParams;
      const send = (json, status = 200) => route.fulfill({ json, status });
      if (p === "/orders") return route.fulfill({ path: "dist/index.html", contentType: "text/html" });
      if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
      if (["/api/auth/me", "/api/auth/refresh"].includes(p)) return send({ id: "test", role: "manager", csrf_token: "mock", display_name: "Tester", email: "test@example.test" });
      if (p === "/api/onec-orders") {
        if (failed) return send({ detail: "Нет ответа от 1С" }, 504);
        const size = Number(q.get("page_size")), start = (Number(q.get("page")) - 1) * size;
        const filtered = rows.filter(r => r.number.includes(q.get("q") || ""));
        return send({ total: filtered.length, orders: filtered.slice(start, start + size) });
      }
      if (p.startsWith("/api/onec-orders/")) {
        const row = rows.find(r => p.endsWith(r.id));
        return send({ ...row, recipient, items: [item], posted: true, carrier: "EMS",
          weight_kg: "1.5", length: "20", width: "14", height: "12", shipping: "23.45",
          refunded: "0", discount: "0", extra: "0", comment: "Test note" });
      }
      if (p.startsWith("/api/ems/")) {
        emsCalls.push(p + url.search);
        if (p.endsWith("/settings")) return send({ missing: [] });
        if (p === "/api/ems/documents") return send(documents);
        if (route.request().method() === "POST") {
          const body = route.request().postDataJSON();
          if (body.mode !== "preview" || body.confirm || !p.includes(rows[25].id)) errors.push("wrong preview");
          documents.push({ id: "preview", mode: "preview", state: "ready", printable: true, created: new Date().toISOString() });
          return send(documents[0]);
        }
        return send({ ...rows[25], sender: {}, blocked: [], issues: [], revision: "sample",
          declaration: { description: "CAR PARTS", hs: "1111", qty: 1, grams: 1500, origin: "KR", cents: 10000 },
          parcel: { recipient, gross: 1500, country: "AU", items: [item], service: "31", tax_id: "" } });
      }
      return send({ ok: true, items: [], warnings: [], unread: 0 });
    });
    await page.goto("https://orders.example.test/orders");
    const button = name => page.getByRole("button", { name, exact: true });
    const text = s => page.getByText(s, { exact: true });
    await text("1–25 из 60").waitFor();
    assert.equal(await page.locator(".oc-register tbody tr").count(), 25);
    await page.locator("nav").getByRole("button", { name: "Заказы", exact: true }).waitFor();
    await page.locator(".oc-pager").getByText("2", { exact: true }).click();
    await text("26–50 из 60").waitFor();
    await text("Test buyer 25").click();
    await text("TEST-PART").waitFor();
    await text("Test note").waitFor();
    assert.equal(emsCalls.length, 0);
    await button("Сформировать EMS").click();
    await text("CAR PARTS").waitFor();
    assert.equal(await page.locator(".ems-search").count(), 0);
    assert.ok(emsCalls.includes("/api/ems/invoices/" + rows[25].id));
    assert.ok(emsCalls.filter(x => x.includes("/documents")).every(x => x.endsWith("?invoice_id=" + rows[25].id)));
    await button("Сформировать PDF").click();
    await text("Бланк EMS · A4").waitFor();
    await button("К заказу").click();
    await button("Закрыть заказ").click();
    await text("26–50 из 60").waitFor();
    await page.getByLabel("Заказов на странице").selectOption("50");
    await text("1–50 из 60").waitFor();
    await page.getByLabel("Поиск заказов").fill("1059");
    await button("Найти").click();
    await text("1–1 из 1").waitFor();
    await text("Test buyer 59").waitFor();
    await button("Сбросить поиск").click();
    await text("1–50 из 60").waitFor();
    failed = true;
    await button("Обновить").click();
    await text("Нет ответа от 1С").waitFor();
    failed = false;
    await button("Обновить").click();
    await text("Нет ответа от 1С").waitFor({ state: "hidden" });
    for (const width of [1366, 390]) {
      await page.setViewportSize({ width, height: 850 });
      const scroll = await page.locator(".oc-scroll").evaluate(el => [el.clientWidth, el.scrollWidth]);
      assert.equal(scroll[0], scroll[1], "list overflow at " + width);
      if (process.env.PREVIEW_DIR) {
        await fs.mkdir(process.env.PREVIEW_DIR, { recursive: true });
        await page.screenshot({path: path.join(process.env.PREVIEW_DIR, "orders-" + width + ".png")});
      }
    }
    await text("Test buyer 0").click();
    await text("TEST-PART").waitFor();
    assert.equal(await page.locator(".oc-detail").evaluate(el => el.scrollWidth - el.clientWidth), 0);
    assert.deepEqual(errors, []);
    console.log("OK: navigation, pages, search, details, scoped EMS preview, retry, desktop and mobile");
  } catch (e) {
    console.error(errors, (await page.locator("body").innerText()).slice(0, 400));
    throw e;
  } finally { await browser.close(); }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
