// Run in frontend after npm run build. All requests, including send, are intercepted.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ serviceWorkers: "block" });
    page.setDefaultTimeout(12000);
    const errors = [], actions = [], messages = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(() => {
      window.WebSocket = class {
        constructor() { window.testSocket = this; }
        addEventListener() {}
        close() {}
      };
      Object.defineProperty(navigator, "clipboard", { value: {
        writeText: async text => { window.copied = text; },
      } });
    });
    const stamp = new Date().toISOString();
    const chat = { id: "chat", chat_type: "whatsapp", channel_id: "test", name: "Test", phone: "",
      state: "waiting_us", order_numbers: [], updated_at: stamp, inbound_seq: 1,
      translation: { translate_outgoing: true, translation_client_language: "es" } };
    const ordinary = { id: "ordinary", state: "ready", decision: "pending", language: "en",
      body: "Normal reply", manager_text: "Normal reply", manager_language: "en", policy: { kind: "template" } };
    let items = ["101", "102", "103"].map(number => ({
      id: "d" + number, number, language: "en", client_language: "es",
      text: "Order " + number, english_text: "Order " + number, client_text: "Pedido " + number,
      expires_at: new Date(Date.now() + (number === "103" ? -1 : 1) * 86400000).toISOString(),
      basis: { order_number: number, country: "AU", checked_at: stamp,
        lines: ["market", "rhd"].map(kind => ({ line: 2, part: "84710TEST", description: "Test part", kind })) },
    }));
    const orderId = "11111111-1111-4111-8111-111111111111";
    const copy = "Order 104\nTest part 84710TEST";
    const notices = [
      { title: "Test order 101", text: "AU", order_number: "101", order_id: orderId, conversation_id: "chat" },
      { title: "Test order 104", text: "US", order_number: "104", order_id: "other", copy_body: copy },
    ].map((payload, i) => ({ id: "n" + i, payload, kind: "order.market", created_at: stamp, read_at: null }));
    await page.route("**/*", route => {
      const req = route.request(), p = new URL(req.url()).pathname;
      const send = (json, status = 200) => route.fulfill({ json, status });
      if (p === "/") return route.fulfill({ path: "dist/index.html", contentType: "text/html" });
      if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
      if (p.startsWith("/api/auth/")) return send({ id: "manager", name: "Test", display_name: "Test",
        email: "manager@example.invalid", role: "admin", csrf_token: "mock" });
      if (p === "/api/me/language") return send({ language: "en" });
      if (p === "/api/integrations/health") return send({ warnings: [] });
      if (p === "/api/tasks") return send({ items: [], total: 0 });
      if (p === "/api/notifications") return send({ items: notices, unread: notices.filter(n => !n.read_at).length });
      if (p === "/api/notifications/read") {
        for (const n of notices) if (req.postDataJSON().ids.includes(n.id)) n.read_at = stamp;
        return send({ ok: true });
      }
      if (p === "/api/onec-orders/" + orderId) return send({ detail: "Test order requested" }, 404);
      if (p === "/api/conversations") return send([chat]);
      if (p === "/api/conversations/chat") return send(chat);
      if (p.endsWith("/counts")) return send({ all: 1, waiting_us: 1 });
      if (p.endsWith("/position")) return send({ position: 0 });
      if (p.endsWith("/customer")) return send({ clients: [], status: "not_found" });
      if (p.endsWith("/draft") && req.method() === "GET") return send({ enabled: true, configured: true, item: ordinary });
      if (p.endsWith("/messages") && req.method() === "GET") return send(messages);
      if (p === "/api/conversations/chat/order-drafts") return send({ items });
      if (p.startsWith("/api/order-drafts/") && req.method() === "POST") {
        const body = req.postDataJSON();
        actions.push([p, body]);
        if (p.endsWith("/d101/send") && !body.value_confirmation) return send({ detail: {
          code: "confirm_draft_values", removed: ["101"], added: ["501"], confirmation: "confirm-test",
        } }, 409);
        if (p.endsWith("/d102/send")) return send({ detail: {
          code: "translation_values", source: "Order 102", translation: "Pedido 012",
        } }, 422);
        items = items.filter(d => d.id !== p.split("/")[3]);
        return send({ ok: true });
      }
      if (req.method() !== "GET" && /\/messages$|\/drafts?\//.test(p)) errors.push("Unexpected write " + p);
      if (p === "/health") return send({ ok: true });
      return send([]);
    });
    await page.goto("https://crm.test/?conversation=chat");
    const byName = (scope, name) => scope.getByRole("button", { name, exact: true });
    const order = n => byName(page, "По заказу №" + n);
    const box = page.locator(".crm-order-draft");
    const composer = page.locator(".crm-editor textarea").first();
    const checkOrdinary = async () => {
      const toggle = page.getByTitle("AI-помощник · Alt+A");
      await toggle.click();
      await page.locator(".ai-draft-body").filter({ hasText: "Normal reply" }).waitFor();
      await toggle.click();
    };
    await order(101).waitFor();
    await order(102).waitFor();
    assert.equal(await order(103).count(), 0);
    await checkOrdinary();
    await composer.fill("Independent unsent text");
    for (const author of ["customer", "whatsapp_auto"]) {
      const incoming = author === "customer";
      messages.push({ id: author, kind: "text", text: author, author_type: author,
        status: incoming ? "inbound" : "sent", direction: incoming ? "in" : "out", version: 1, created_at: stamp });
      const refreshed = page.waitForResponse(r => r.url().endsWith("/chat/order-drafts"));
      await page.evaluate(() => window.testSocket.onmessage({ data: JSON.stringify({ type: "messages.changed" }) }));
      await refreshed;
      await order(101).waitFor();
      await order(102).waitFor();
    }
    assert.deepEqual(actions, []);
    await order(101).click();
    await box.getByText("На чём основан ответ").click();
    await box.getByText(/Строка 2 .*84710TEST.*Правый руль/).waitFor();
    await box.getByText(/Строка 2 .*84710TEST.*Корейский рынок/).waitFor();
    await box.locator("summary").filter({ hasText: "Клиенту" }).click();
    await box.getByText("Pedido 101").waitFor();
    await byName(box, "Изменить").click();
    await box.locator("textarea").first().fill("Order 501");
    await box.getByRole("button", { name: /^Отправить · / }).click();
    await byName(box, "Подтвердить отправку").click();
    await box.waitFor({ state: "detached" });
    const edited = { final_text: "Order 501", source_language: "en", target_language: "es" };
    assert.deepEqual(actions, [
      ["/api/order-drafts/d101/send", edited],
      ["/api/order-drafts/d101/send", { ...edited, value_confirmation: "confirm-test" }],
    ]);
    assert.equal(await order(101).count(), 0);
    assert.equal(await composer.inputValue(), "Independent unsent text");
    await order(102).click();
    await byName(box, "Язык отправки").click();
    await page.getByText(/На языке менеджера, без перевода/).click();
    await box.getByRole("button", { name: /^Отправить · / }).click();
    await box.getByText(/Перевод изменил значения/).waitFor();
    assert.equal(await byName(box, "Подтвердить отправку").count(), 0);
    await byName(box, "Отклонить").click();
    await byName(box, "Подтвердить отклонение").click();
    await box.waitFor({ state: "detached" });
    assert.deepEqual(actions.slice(2), [
      ["/api/order-drafts/d102/send", { source_language: "en", target_language: "en" }],
      ["/api/order-drafts/d102/reject", {}],
    ]);
    assert.equal(await page.locator(".crm-order-drafts").count(), 0);
    assert.equal(await composer.inputValue(), "Independent unsent text");
    await checkOrdinary();
    await byName(page, "Уведомления").click();
    const notice = n => page.locator(".order-market-notice").filter({ hasText: "Test order " + n });
    await byName(notice(104), "Скопировать текст").click();
    await notice(104).getByText("Текст скопирован").waitFor();
    assert.equal(await page.evaluate(() => window.copied), copy);
    assert.equal(await notice(104).getByRole("link").count(), 0);
    await byName(notice(101), "Открыть заказ").click();
    await page.getByText("Test order requested").waitFor();
    await byName(page, "К уведомлениям").click();
    const chatLink = notice(101).getByRole("link", { name: "Открыть диалог" });
    assert.equal(await chatLink.getAttribute("href"), "/?conversation=chat");
    await chatLink.click();
    await notice(101).waitFor({ state: "hidden" });
    assert.deepEqual(errors, []);
    console.log("Order drafts, translation, independent composer and notifications passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
