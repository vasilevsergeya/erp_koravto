// Run after npm run build. This test never contacts ERP or a carrier.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const path = require("node:path");

const numbers = { number: "WEB-1", number_1c: "INV-1", project: "Test", sales_channel_number: "WEB-1" };
const account = { name: "Test", realizations: ["WEB-1"],
  orders: [{ ...numbers, amount: 10, shipping_number: "" }] };
const invoice = {
  id: "00000000-0000-4000-8000-000000000001", number: "INV-1", channel: "WEB-1",
  client: "Test", date: "2026-01-20T09:00:00", amount: "10", country: "US", project: "Test",
  recipient: { city: "Test" }, items: [], currency_name: "USD", weight_kg: null,
  shipping: "12", refunded: "0", discount: "0", extra: "0",
};
const options = [
  { name: "FedEx International Economy", amount: "54000", currency: "KRW", usd: "40.10", delivery_date: "2026-02-01" },
  { name: "FedEx International Priority", amount: "80", currency: "USD" },
  { name: "EMS", amount: "20000", currency: "KRW", days_min: 4, days_max: 7 },
  { name: "EMS Premium", error: "Приём приостановлен" },
];

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  try {
    for (const mail of [false, true]) {
      const page = await browser.newPage({ viewport: { width: mail ? 390 : 1366, height: 840 } });
      page.setDefaultTimeout(6000);
      const errors = [];
      const dialog = { id: "dialog", chat_type: mail ? "email" : "whatsapp", name: "Test",
        display_name: "Test", state: "waiting_us", phone: "", order_numbers: ["DUP"],
        updated_at: "2026-01-01T10:00:00Z", inbound_seq: 1 };
      let quotes = 0, reads = 0;
      page.on("pageerror", e => errors.push(e.message));
      await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
      await page.route("**/*", async route => {
        const req = route.request(), p = new URL(req.url()).pathname;
        const send = json => route.fulfill({ json });
        if (p === "/mail" || p === "/") return route.fulfill({ path: "dist/index.html", contentType: "text/html" });
        if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
        if (p === "/api/auth/me" || p === "/api/auth/refresh")
          return send({ id: "test", role: "manager", csrf_token: "mock", display_name: "Test" });
        if (p === "/api/ems/search") {
          const n = req.postDataJSON().number;
          if (n === "DUP") return send({ invoices: [1, 2].map(i => ({
            ...invoice, channel: n, id: String(i), number: "D-" + i,
          })) });
          if (n !== "INV-1") errors.push("Wrong reference");
          return send({ invoices: [invoice] });
        }
        if (p === "/api/onec-orders/" + invoice.id) { reads++; return send(invoice); }
        if (p === "/api/onec-orders/" + invoice.id + "/delivery") {
          if (req.method() !== "POST" || req.postData()) errors.push("Unexpected payload");
          if (++quotes === 1) return send({ order: invoice, options: [], missing: ["вес посылки, кг"] });
          return send({ order: { ...invoice, weight_kg: "1.25" }, missing: [], options });
        }
        if (p.startsWith("/api/ems/") || p.startsWith("/api/onec-orders/")) errors.push(p);
        if (p === "/api/conversations") return send([dialog]);
        if (p.endsWith("/position")) return send({ position: 0 });
        if (p === "/api/conversations/dialog") return send(dialog);
        if (p.endsWith("/counts")) return send({ all: 1 });
        if (p.endsWith("/customer")) return send({ status: "matched", clients: [account] });
        if (p.endsWith("/draft")) return send({ enabled: false });
        if (p === "/api/me/language") return send({ language: "en" });
        if (p === "/api/mail/status") return send({ configured: true, updated_at: new Date().toISOString() });
        if (p === "/api/tasks" || p === "/api/notifications") return send({ items: [], total: 0, unread: 0 });
        return send([]);
      });
      const url = "https://orders.example.test/" + (mail ? "mail" : "") + "?conversation=dialog";
      await page.goto(url);
      const button = name => page.getByRole("button", { name, exact: true });
      const editor = page.locator(".crm-editor textarea");
      await editor.fill("Черновик");
      if (mail) await button("Открыть карточку").click();
      await button("Открыть заказ WEB-1").click();
      await button("Рассчитать доставку").waitFor();
      assert.equal(quotes, 0);
      await button("Рассчитать доставку").click();
      await page.getByText(/Заполните .*вес посылки/).waitFor();
      await button("Повторить расчёт").click();
      const table = page.locator(".oc-delivery");
      await table.waitFor();
      assert.equal(await table.locator("tbody tr").count(), 4);
      const text = await table.innerText();
      for (const value of ["01.02.2026", "4–7 дн.", "Срок не указан", "Приём приостановлен", "40,10 USD"])
        assert.ok(text.includes(value), value);
      assert.ok(await table.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "rates overflow");
      await page.locator(".oc-detail dd").getByText("1,25", { exact: true }).waitFor();
      await button("К диалогу").click();
      await page.waitForFunction(() => !history.state?.crmOrder);
      await button("Открыть заказ DUP").click();
      await page.getByText("Выберите накладную").waitFor();
      assert.equal(await page.locator(".oc-match").count(), 2);
      assert.equal(reads, 1);
      await page.goBack();
      await page.locator(".oc-match").first().waitFor({ state: "hidden" });
      if (mail) await button("Закрыть карточку").click();
      assert.equal(await editor.inputValue(), "Черновик");
      assert.equal(page.url(), url);
      assert.equal(quotes, 2);
      assert.deepEqual(errors, []);
      await page.close();
    }
    console.log("OK: WhatsApp + mail, mobile and desktop, 1C refresh, duplicate numbers, back, draft, rates");
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
