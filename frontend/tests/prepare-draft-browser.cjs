const assert = require("node:assert/strict");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage();
    await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    const chat = { id: "album", chat_type: "whatsapp", name: "Buyer", state: "waiting_us",
      order_numbers: [], updated_at: "2026-03-01T10:00:00Z", inbound_seq: 3 };
    let item;
    let requests = 0;
    await page.route("**/health", route => route.fulfill({ json: { ok: true } }));
    await page.route("**/api/**", async route => {
      const path = new URL(route.request().url()).pathname;
      let json = [];
      if (path === "/api/auth/me" || path === "/api/auth/refresh")
        json = { id: "manager", email: "manager@example.invalid", role: "admin", csrf_token: "test" };
      else if (path === "/api/me/language") json = { language: "en" };
      else if (path.endsWith("/position")) json = { position: 0 };
      else if (path.endsWith("/counts")) json = { all: 1 };
      else if (path === "/api/conversations") json = [chat];
      else if (path === "/api/conversations/album") {
        if (route.request().method() === "PATCH") {
          assert.deepEqual(route.request().postDataJSON(), { needs_human: false });
          chat.needs_human = false;
        }
        json = chat;
      }
      else if (path.endsWith("/customer")) json = { status: "not_found", clients: [] };
      else if (path.endsWith("/draft")) json = { configured: true, enabled: true, item };
      else if (path.endsWith("/draft/regenerate") && route.request().method() === "POST") {
        requests++;
        item = { ...item, decision: "pending", state: "queued" };
        json = item;
      } else if (path === "/api/notifications" || path === "/api/tasks") json = { items: [], total: 0 };
      else if (path === "/api/integrations/health") json = { warnings: [] };
      await route.fulfill({ json });
    });
    const url = (process.env.CRM_TEST_BASE_URL || "http://127.0.0.1:5173") + "/?conversation=album";
    for (const state of ["queued", "generating"]) {
      for (const decision of ["pending", "superseded"]) {
        item = { id: "draft", state, decision, reason: decision === "superseded" ? "new_message" : "",
          body: "", policy: {} };
        await page.goto(url);
        await page.getByTitle("AI-помощник · Alt+A").click();
        const panel = page.getByRole("region", { name: "Панель AI-помощника" });
        const prepare = panel.getByRole("button", { name: "Подготовить", exact: true });
        await prepare.waitFor();
        assert.equal(await prepare.isDisabled(), decision === "pending", state + "/" + decision);
        if (decision === "superseded") {
          await prepare.click();
          await panel.getByText("Готовится ответ AI…", { exact: true }).waitFor();
          assert.equal(await prepare.isDisabled(), true);
        }
      }
    }
    for (const [reason, hint] of [
      ["", "Клиент ничего не спросил. Чтобы ответить, нажмите «Подготовить»."],
      ["empty_customer_block", "После нашего ответа клиент ничего не написал."],
    ]) {
      item = { id: "draft", state: "off", decision: "pending", reason, body: "",
        policy: { suggestions: reason ? [] : ["T65"] } };
      await page.goto(url);
      await page.getByTitle("AI-помощник · Alt+A").click();
      const panel = page.getByRole("region", { name: "Панель AI-помощника" });
      await panel.getByText("Ответ не нужен", { exact: true }).waitFor();
      await panel.getByText(hint, { exact: true }).waitFor();
      if (!reason) await panel.getByText("Подсказки: T65").waitFor();
      await panel.getByRole("button", { name: "Подготовить", exact: true }).click();
      await panel.getByText("Готовится ответ AI…", { exact: true }).waitFor();
    }
    assert.equal(requests, 4);
    chat.needs_human = true;
    chat.human_reason = "Проверьте совместимость детали по каталогу и дополните ответ перед отправкой.";
    item = { id: "draft", state: "ready", decision: "pending", body: "Draft", policy: {} };
    await page.goto(url);
    const notice = page.locator(".crm-manager-notice");
    const assistant = page.locator(".crm-assistant-row");
    await notice.getByText(chat.human_reason, { exact: true }).waitFor();
    await assistant.getByText("Черновик готов").waitFor();
    for (const width of [1366, 390, 320]) {
      await page.setViewportSize({ width, height: 768 });
      const box = await notice.boundingBox();
      const row = await assistant.boundingBox();
      assert.ok(box.y + box.height <= row.y + 0.5, "Warning must sit above the assistant");
      assert.ok(await notice.evaluate(el => el.scrollWidth <= el.clientWidth));
      assert.ok(await assistant.evaluate(el => el.scrollWidth <= el.clientWidth));
    }
    await notice.getByRole("button", { name: "Снять отметку" }).click();
    await notice.waitFor({ state: "detached" });
    assert.equal(chat.needs_human, false);
    await assistant.getByText("Черновик готов").waitFor();
    console.log("Prepare passed for pending and superseded drafts in queued, generating, and off states.");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
