const assert = require("node:assert/strict");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH, args: ["--no-sandbox"] });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 680 } });
    const base = process.env.CRM_TEST_BASE_URL || "http://127.0.0.1:5173";
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    const templates = Array.from({ length: 60 }, (_, i) => ({
      code: "T" + String(i + 1).padStart(2, "0"), title: "Order status " + (i + 1),
      body: "Order [ORDER NUMBER] is ready.", kind: "Заказ", fields: ["order_no"], groups: [], version: 1,
    }));
    const chat = { id: "chat", chat_type: "whatsapp", name: "Buyer", state: "waiting_us", phone: "+12025550123",
      order_numbers: ["DIALOG-1", "WEB-10"], updated_at: "2026-01-02T00:00:00Z", inbound_seq: 1 };
    const mail = { ...chat, id: "mail", chat_type: "email", email: "buyer@example.test", order_numbers: [] };
    const account = { name: "Buyer", realizations: ["WEB-10", "WEB-900", "WEB-10"] };
    const newSnapshot = Promise.withResolvers();
    let rendered;
    await page.route("**/api/**", async (route) => {
      const url = new URL(route.request().url()), path = url.pathname;
      let json = [];
      if (path === "/api/auth/me" || path === "/api/auth/refresh")
        json = { id: "manager", email: "manager@example.test", role: "admin", csrf_token: "test" };
      else if (path === "/api/me/language") json = { language: "en" };
      else if (path === "/api/conversations") json = [url.searchParams.get("medium") === "email" ? mail : chat];
      else if (path.endsWith("/position")) json = { position: 0 };
      else if (path.endsWith("/counts")) json = { all: 1 };
      else if (path === "/api/conversations/chat") json = chat;
      else if (path === "/api/conversations/mail") json = mail;
      else if (path === "/api/conversations/chat/customer") json = { status: "matched", clients: [account] };
      else if (path === "/api/conversations/mail/customer") json = await newSnapshot.promise;
      else if (path === "/api/reply-templates") json = templates;
      else if (path === "/api/quick-replies") json = [{ id: "old", title: "Legacy", body: "Order {номер_заказа}" }];
      else if (path.endsWith("/render")) {
        rendered = route.request().postDataJSON();
        json = { text: "Order " + rendered.values.order_no + " is ready.", template_proof: "proof" };
      } else if (path.endsWith("/draft")) json = { enabled: false };
      else if (path === "/api/notifications" || path === "/api/tasks") json = { items: [], total: 0, unread: 0 };
      else if (path === "/api/integrations/health") json = { warnings: [] };
      await route.fulfill({ json });
    });
    const picker = page.getByRole("button", { name: "Быстрые ответы", exact: true });
    const search = page.getByRole("combobox", { name: "Поиск шаблона" });
    const list = page.locator(".quick-reply-list");
    const first = list.getByRole("option").first();
    const order = page.getByRole("textbox", { name: /^Номер заказа/ });
    const editor = page.locator(".crm-editor textarea");
    await page.goto(base + "/?conversation=chat");
    await picker.click();
    await first.waitFor();
    assert.match(await first.textContent(), /T01.*Order \[ORDER NUMBER\]/);
    assert.equal(await first.getAttribute("aria-selected"), "true");
    const bounds = await list.boundingBox();
    assert.ok(bounds.y < 180 && bounds.height > 400 && bounds.y + bounds.height <= 680);
    await list.evaluate((el) => { el.scrollTop = el.scrollHeight; });
    await search.press("Escape");
    await picker.click();
    await first.waitFor();
    assert.equal(await list.evaluate((el) => el.scrollTop), 0);
    await search.press("Enter");
    await order.waitFor();
    assert.equal(await order.inputValue(), "WEB-10");
    await order.click();
    const numbers = page.getByRole("option");
    assert.deepEqual(await numbers.allTextContents(), ["WEB-10", "WEB-900", "DIALOG-1"]);
    await page.getByRole("option", { name: "WEB-900", exact: true }).click();
    await page.getByRole("button", { name: "Подготовить текст" }).click();
    await page.getByRole("button", { name: "Вставить в редактор" }).click();
    assert.equal(rendered.values.order_no, "WEB-900");
    assert.equal(await editor.inputValue(), "Order WEB-900 is ready.");

    await editor.fill("/Legacy");
    await search.press("Enter");
    assert.equal(await order.inputValue(), "WEB-10");
    await page.getByRole("button", { name: "Вставить в сообщение" }).click();
    assert.equal(await editor.inputValue(), "Order WEB-10");

    await page.goto(base + "/mail?conversation=mail");
    await picker.click();
    await first.click();
    assert.equal(await order.inputValue(), "");
    await order.fill("MANUAL-007");
    newSnapshot.resolve({ status: "matched", clients: [account] });
    await page.locator(".onec-customer-details").getByText("WEB-900").waitFor();
    assert.equal(await order.inputValue(), "MANUAL-007");
    await page.getByRole("button", { name: "Подготовить текст" }).click();
    await page.getByRole("button", { name: "Вставить в редактор" }).click();
    assert.equal(await editor.inputValue(), "Order MANUAL-007 is ready.");

    await page.route("**/api/conversations/mail/customer", (route) => route.fulfill({ json: {
      status: "multiple", clients: [], candidates: [account],
    } }));
    await page.reload();
    await editor.fill("/Legacy");
    await search.press("Enter");
    assert.equal(await order.inputValue(), "");
    const insert = page.getByRole("button", { name: "Вставить в сообщение" });
    await order.fill("   ");
    assert.equal(await insert.isEnabled(), false);
    await order.fill("00045");
    await insert.click();
    assert.equal(await editor.inputValue(), "Order 00045");
    assert.deepEqual(errors, []);
    console.log("Quick reply list, keyboard selection, 1C defaults, delayed lookup and manual entry passed.");
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exitCode = 1; });
