// Run after npm run build. This test never contacts ERP or a carrier.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const path = require("node:path");

const numbers = { number: "WEB-1", number_1c: "INV-1", project: "Test", sales_channel_number: "WEB-1" };
const tracking = "EG000000009KR";
const delivery = { status: "in_transit", label: "В пути", event_at: "2026-01-21T11:30:00Z",
  checked_at: "2026-01-21T12:00:00Z", unavailable: true };
const account = { name: "Test", realizations: ["WEB-1"],
  orders: [{ ...numbers, date: "2026-01-20", amount: 10, shipping_number: tracking, delivery }] };
const invoice = {
  tracking, delivery,
  id: "00000000-0000-4000-8000-000000000001", number: "INV-1", channel: "WEB-1",
  client: "Test", date: "2026-01-20T09:00:00", amount: "10", country: "US", project: "Test",
  recipient: { city: "Test" }, receipt_status: "ok",
  items: ["2", "1", "0", "3"].map((received_qty, i) => ({
    part: "ITEM-" + i, description: "Test item", qty: "2", received_qty, price: "1", amount: "2",
  })),
  extra_received: [{part:"EXTRA", description:"Test", received_qty:"4"}],
  linked_dialogs: [
    {id:"mail-1", channel:"email", label:"Email"},
    {id:"chat-1", channel:"whatsapp", label:"WhatsApp"},
  ],
  currency_name: "USD", weight_kg: null, length: "0", width: "0", height: "0",
  packaging_type: "UNSUPPORTED", packaging_types: [{code:"YOUR_PACKAGING", name:"Своя упаковка", sizes:""}],
  shipping: "12", refunded: "0", discount: "0", extra: "0",
};
const options = [
  { name: "EMS Premium", service: null, error: "Приём приостановлен" },
  { name: "EMS", service: "31", amount: "20000", currency: "KRW", days_min: 4, days_max: 7, delivery_date: "2026-02-05", calculated_date: true },
  { name: "FedEx International Economy", service: "INTERNATIONAL_ECONOMY", amount: "54000", currency: "KRW", usd: "40.10", delivery_date: "2026-02-01" },
  { name: "FedEx International Priority", service: "FEDEX_INTERNATIONAL_PRIORITY", amount: "80", currency: "USD" },
];

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  try {
    for (const mail of [false, true]) {
      const page = await browser.newPage({ viewport: { width: mail ? 390 : 1366, height: 840 } });
      page.setDefaultTimeout(6000);
      const errors = [];
      const dialog = { id: "chat-1", chat_type: "whatsapp", name: "Test",
        display_name: "Test", state: "waiting_us", phone: "", order_numbers: ["DUP"],
        updated_at: "2026-01-01T10:00:00Z", inbound_seq: 1 };
      const emailDialog = { ...dialog, id: "mail-1", chat_type: "email" };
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
          assert.equal(req.method(), "POST");
          assert.deepEqual(req.postDataJSON(), { packaging_type: "YOUR_PACKAGING", gross: 1650, length: 20, width: 15, height: 7 });
          if (++quotes === 1) return send({ order: invoice, options: [], missing: ["страна получателя"] });
          return send({ order: { ...invoice, weight_kg: "1.25" }, missing: [], options });
        }
        if (p.startsWith("/api/ems/") || p.startsWith("/api/fedex/") || p.startsWith("/api/onec-orders/")) errors.push(p);
        if (p === "/api/conversations") return send([new URL(req.url()).searchParams.get("medium") === "email" ? emailDialog : dialog]);
        if (p.endsWith("/position")) return send({ position: 0 });
        if (p === "/api/conversations/chat-1") return send(dialog);
        if (p === "/api/conversations/mail-1") return send(emailDialog);
        if (p.endsWith("/counts")) return send({ all: 1 });
        if (p.endsWith("/customer")) return send({ status: "matched", clients: [account] });
        if (p.endsWith("/draft")) return send({ enabled: false });
        if (p === "/api/me/language") return send({ language: "en" });
        if (p === "/api/mail/status") return send({ configured: true, updated_at: new Date().toISOString() });
        if (p === "/api/tasks" || p === "/api/notifications") return send({ items: [], total: 0, unread: 0 });
        return send([]);
      });
      const url = "https://orders.example.test/" + (mail ? "mail" : "") + "?conversation=" + (mail ? emailDialog.id : dialog.id);
      await page.goto(url);
      const button = name => page.getByRole("button", { name, exact: true });
      const editor = page.locator(".crm-editor textarea");
      await editor.fill("Черновик");
      if (mail) await button("Открыть карточку").click();
      const summary = page.locator(".onec-order-summary").first();
      await summary.waitFor();
      assert.equal(await summary.locator("time").innerText(), "20.01.2026");
      assert.match(await summary.innerText(), /10[.,]00/);
      const toggle = summary.locator(".onec-order-toggle");
      assert.equal(await toggle.getAttribute("aria-expanded"), "false");
      assert.equal(await page.locator(".onec-order-fields").count(), 0);
      assert.ok(await summary.evaluate(el => el.scrollWidth <= el.clientWidth + 1 && el.clientHeight <= 34));
      await toggle.click();
      await page.locator(".onec-order-fields").first().getByText("INV-1").waitFor();
      const track = page.locator(".onec-tracking-number").first();
      assert.equal(await track.locator(".tracking-value").innerText(), tracking);
      const badge = track.locator(".delivery-badge");
      assert.equal(await badge.innerText(), "В пути");
      assert.match(await badge.getAttribute("title"), /Событие.*Проверено.*Не удалось обновить/s);
      assert.ok(await track.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
      await toggle.click();
      await button("Открыть заказ WEB-1").click();
      await button("Рассчитать доставку").waitFor();
      assert.equal(await page.locator(".oc-detail .delivery-badge").innerText(), "В пути");
      assert.equal(quotes, 0);
      await button("Диалог в WhatsApp").waitFor();
      await button("Диалог в почте").waitFor();
      assert.equal(await page.locator(".oc-complete").count(), 1);
      assert.equal(await page.locator(".oc-complete .oc-received").innerText(), "2");
      assert.deepEqual(await page.locator(".oc-received").allTextContents(), ["2","1","0","3","4"]);
      assert.equal(await page.locator(".oc-extra").count(), 1);
      assert.equal(await page.locator(".oc-complete td").first().evaluate(
        el => getComputedStyle(el).backgroundColor), "rgb(237, 249, 243)");
      const packing = page.locator(".oc-packing");
      const quote = button("Рассчитать доставку");
      assert.ok(await quote.isDisabled());
      assert.ok(await packing.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "parcel overflow");
      const field = name => packing.getByLabel(name, { exact: true });
      const gross = field("Вес брутто, г");
      assert.equal(await gross.inputValue(), "");
      await gross.fill("1650");
      for (const [i, side] of ["Длина", "Ширина", "Высота"].entries())
        await field(side + ", см").fill(["20", "15", "7"][i]);
      assert.ok(await quote.isDisabled(), "unknown package needs an explicit choice");
      await field("Тип упаковки").selectOption("YOUR_PACKAGING");
      await quote.click();
      await page.getByText(/Заполните .*страна получателя/).waitFor();
      assert.equal(await page.locator(".oc-delivery").count(), 0);
      await button("Повторить расчёт").click();
      const table = page.locator(".oc-delivery");
      await table.waitFor();
      assert.equal(await table.locator("tbody tr").count(), 4);
      const text = await table.innerText();
      for (const value of ["01.02.2026", "05.02.2026", "Дата не указана", "Приём приостановлен", "40,10 USD"])
        assert.ok(text.includes(value), value);
      assert.equal(await table.locator("tbody tr").first().locator("td.oc-num b").innerText(), "40,10 USD");
      assert.ok((await table.locator("td.oc-num small").first().innerText()).includes("₩"));
      assert.ok(!text.includes("дн."));
      const option = name => table.getByRole("radio", {name, exact: true});
      assert.equal(await table.getByRole("radio").count(), 4);
      assert.deepEqual(await table.locator("tbody tr td:first-child b").allTextContents(),
        ["FedEx International Economy", "FedEx International Priority", "EMS", "EMS Premium"]);
      assert.ok(await option("FedEx International Economy").isChecked());
      assert.ok(await button("Сформировать квитанцию FedEx").isEnabled());
      assert.ok(await option("EMS Premium").isDisabled());
      await option("FedEx International Priority").check();
      await button("Сформировать квитанцию FedEx").waitFor();
      await option("EMS").check();
      assert.ok(!await option("FedEx International Priority").isChecked());
      await button("Сформировать квитанцию EMS").waitFor();
      assert.ok(await table.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "rates overflow");
      await page.locator(".oc-detail dd").getByText("1,25", { exact: true }).waitFor();
      assert.equal(await gross.inputValue(), "1650");
      await gross.fill("1550");
      assert.equal(await table.count(), 0, "discard stale rates after edits");
      await button("Вернуть данные 1С").click();
      assert.equal(await gross.inputValue(), "1250");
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
      if (mail) await button("Открыть карточку").click();
      await button("Открыть заказ WEB-1").click();
      await button(mail ? "Диалог в почте" : "Диалог в WhatsApp").click();
      await page.locator(".oc-detail").waitFor({ state: "hidden" });
      assert.equal(await editor.inputValue(), "Черновик");
      if (mail) await button("Открыть карточку").click();
      await button("Открыть заказ WEB-1").click();
      await button(mail ? "Диалог в WhatsApp" : "Диалог в почте").click();
      await page.waitForURL("https://orders.example.test/" + (mail ? "" : "mail") + "?conversation=" + (mail ? dialog.id : emailDialog.id));
      await page.locator(".crm-thread-header").waitFor();
      await page.locator(".oc-detail").waitFor({ state: "hidden" });
      assert.deepEqual(errors, []);
      await page.close();
    }
    console.log("OK: WhatsApp + mail, mobile and desktop, 1C refresh, duplicate numbers, back, draft, rates");
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
