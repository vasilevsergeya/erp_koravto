const assert = require("node:assert/strict");
const { chromium } = require("playwright");

async function checkMarketSettings(page) {
  const modes = Object.fromEntries(["greeting", "order_status", "availability_price", "shipping",
    "payment", "return_complaint", "other"].map(key => [key, ["draft", "draft"]]));
  const names = Array.from({ length: 60 }, (_, i) => "CRASH PAD TEST " + i);
  const config = {
    enabled: true, model: "test", classifier: "test", translation_model: "test", embedding_model: "test",
    summary_model: "test", modes, hours: {}, rates: {}, holidays: [], keywords: [], forbidden: [], human_tags: [],
    market_enabled: true, order_warnings_enabled: true, rhd_countries: ["GB", "IE"], unit_names: ["SHORT ENGINE"], unit_prefixes: [],
    order_lookup_days: 90, order_delay_days: 14, order_status_enabled: false, order_work_statuses: [],
    tracking_enabled: true, combine_templates: true,
    part_groups: [{ key: "dashboard", title: "Торпедо", kind: "market", names, prefixes: [], enabled: true }],
  };
  let saved;
  let saves = 0;
  await page.route("**/api/settings/wazzup/status", route => route.fulfill({ json: { events: [] } }));
  await page.route("**/api/integrations/events/failed*", route =>
    route.fulfill({ json: { failed: 0, pending: 0, items: [] } }));
  await page.route("**/api/ai/settings", route => {
    if (route.request().method() === "PUT") {
      saved = route.request().postDataJSON();
      saves++;
    }
    return route.fulfill({ json: { config: saved?.config || config, configured: true,
      version: saved ? "two" : "one", month_cost: 0 } });
  });
  await page.keyboard.press("Escape");
  await page.locator('.sidebar nav a[href="/settings"]').click();
  await page.getByText("Факты и проверка ответа", { exact: true }).click();
  const combine = page.getByLabel("Собирать один ответ из нескольких шаблонов", { exact: true });
  assert.equal(await combine.isChecked(), true);
  await combine.uncheck();
  await page.getByText("Факты и проверка ответа", { exact: true }).click();
  const form = page.locator(".market-settings");
  await form.locator(":scope > summary").click();
  const save = page.getByRole("button", { name: "Сохранить правила AI" });
  await form.getByText("Предупреждать о различии рынков в ответах", { exact: true }).click();
  const orders = "Предупреждать о различии рынков в заказах";
  assert.ok(await form.getByLabel(orders, { exact: true }).isChecked());
  await form.getByText(orders, { exact: true }).click();
  const countries = form.getByLabel("Страны с левосторонним движением", { exact: true });
  await countries.fill("GB IE BAD");
  assert.ok(await save.isDisabled());
  await countries.fill("gb, IE\nau gb");
  await form.locator("summary").filter({ hasText: "Торпедо" }).click();
  await form.getByPlaceholder("Найти название").fill("test 58");
  await form.getByRole("button", { name: "Найти далее" }).click();
  const catalog = form.getByLabel("Названия деталей в каталоге", { exact: true });
  assert.equal(await catalog.evaluate(el => el.value.slice(el.selectionStart, el.selectionEnd)), "TEST 58");
  await form.locator("summary").filter({ hasText: "Торпедо" }).click();
  await form.getByRole("button", { name: "Добавить группу" }).click();
  assert.ok(await save.isDisabled());
  const group = form.locator("details[open]");
  await group.getByLabel("Название группы").fill("Тестовая группа");
  await group.getByLabel("Вид предупреждения").selectOption("market");
  await group.getByLabel("Названия деталей в каталоге", { exact: true }).fill("TEST, PART\n*LAMP*");
  const prefixes = group.getByLabel("Начала номеров деталей");
  await prefixes.fill("1234");
  assert.ok(await save.isDisabled());
  await prefixes.fill("ABC12 12.34");
  await form.locator("summary").filter({ hasText: "Двигатели, шорт-блоки" }).click();
  await form.getByLabel("Названия агрегатов в каталоге", { exact: true }).fill("SHORT ENGINE\nENGINE ASSY*");
  await form.getByLabel("Начала номеров агрегатов").fill("AAAAA");
  const questions = form.getByText("Вопросы клиента о заказе", { exact: true });
  await questions.click();
  const lookup = form.getByLabel("Срок поиска заказа без номера, дней", { exact: true });
  const delay = form.getByLabel("Обычный срок заказа, дней", { exact: true });
  const enable = form.getByLabel("Готовить ответ о неотправленном заказе по данным 1С", { exact: true });
  assert.equal(await lookup.inputValue(), "90");
  assert.equal(await delay.inputValue(), "14");
  assert.equal(await enable.isChecked(), false);
  assert.ok(await enable.isDisabled());
  for (const [field, invalid, valid] of [[lookup, "366", "365"], [delay, "0", "1"], [delay, "1.5", "15"]]) {
    await field.fill(invalid);
    assert.ok(await save.isDisabled());
    await field.fill(valid);
    assert.ok(await save.isEnabled());
  }
  const statuses = ["Заказ принят", "Ждем товары", "Частично получен"];
  for (const status of statuses) await form.getByText(status, { exact: true }).click();
  assert.ok(await enable.isEnabled());
  const put = page.waitForRequest(r => r.method() === "PUT" && r.url().endsWith("/api/ai/settings"));
  await save.click();
  const result = (await put).postDataJSON();
  assert.equal(result.version, "one");
  assert.equal(result.config.market_enabled, false);
  assert.equal(result.config.order_warnings_enabled, false);
  assert.equal(result.config.order_lookup_days, 365);
  assert.equal(result.config.order_delay_days, 15);
  assert.equal(result.config.order_status_enabled, false);
  assert.equal(result.config.tracking_enabled, true);
  assert.equal(result.config.combine_templates, false);
  assert.deepEqual(result.config.order_work_statuses, statuses);
  assert.deepEqual(result.config.rhd_countries, ["GB", "IE", "AU"]);
  assert.deepEqual(result.config.part_groups[0], config.part_groups[0]);
  assert.deepEqual(result.config.part_groups[1], { key: "custom_1", title: "Тестовая группа",
    kind: "market", enabled: true, names: ["TEST, PART", "*LAMP*"], prefixes: ["ABC12", "12.34"] });
  assert.deepEqual(result.config.unit_names, ["SHORT ENGINE", "ENGINE ASSY*"]);
  assert.deepEqual(result.config.unit_prefixes, ["AAAAA"]);
  // Reload the saved list with replies still off. Declining approval must cancel the PUT.
  await page.locator(".market-settings:not([open]) > summary").click();
  await questions.click();
  assert.equal(await enable.isChecked(), false);
  for (const status of statuses) assert.ok(await form.getByLabel(status, { exact: true }).isChecked());
  await enable.check();
  const declined = page.waitForEvent("dialog").then(async dialog => {
    const text = dialog.message();
    await dialog.dismiss();
    return text;
  });
  await save.click();
  const prompt = await declined;
  assert.match(prompt, /Владелец утвердил/);
  for (const status of statuses) assert.ok(prompt.includes(status));
  assert.equal(saves, 1);
  page.once("dialog", dialog => dialog.accept());
  const approved = page.waitForRequest(r => r.method() === "PUT" && r.url().endsWith("/api/ai/settings"));
  await save.click();
  const enabled = (await approved).postDataJSON().config;
  assert.equal(enabled.order_status_enabled, true);
  assert.equal(enabled.tracking_enabled, true);
  assert.deepEqual(enabled.order_work_statuses, statuses);
}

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
    for (const [kind, reason, label] of [
      ["human", "unit_supply_check", "Двигатель или коробка SsangYong, Renault, GM: проверьте, можем ли поставить"],
      ["human", "unit_wholesale", "Двигатель или коробка: оптовый или контейнерный запрос"],
      ["human", "unit_mixed", "В запросе двигатель или коробка и другие детали"],
      ["human", "order_needs_manager", "Заказ требует решения менеджера"],
      ["human", "order_status_unknown", "Нет данных о приёмке заказа в 1С"],
      ["human", "order_delayed", "Заказ в работе дольше обычного срока"],
      ["template"], ["generate"], ["options"],
    ]) {
      const body = ["template", "generate"].includes(kind) ? "Synthetic reply" : "";
      const note = reason === "order_delayed" ? "Заказ №571, принято 3 из 5" : "Заметка для менеджера " + kind;
      item = { id: "draft", state: kind === "human" ? "escalated" : "ready", decision: "pending",
        reason, language: "en", body, manager_text: body, manager_language: "en",
        policy: { kind, manager_note: note,
          options: kind === "options" ? [{ code: "T32", text: "Synthetic option" }] : [] } };
      await page.goto(url);
      await page.getByTitle("AI-помощник · Alt+A").click();
      const panel = page.getByRole("region", { name: "Панель AI-помощника" });
      await panel.getByText(note, { exact: true }).waitFor();
      if (label) await panel.getByText(label, { exact: true }).waitFor();
      if (body) await panel.getByText(body, { exact: true }).first().waitFor();
      if (kind === "options") await panel.getByText("Synthetic option", { exact: true }).waitFor();
    }
    item = { id: "draft", state: "ready", decision: "pending", language: "en", manager_language: "en",
      body: "Synthetic answer", manager_text: "Synthetic answer", intent: "shipping",
      policy: { kind: "template", uncovered: "Самовывоз", suggestions: ["T15"],
        basis: { templates: { T41: 1, T70: 1 }, rules: {}, examples: [], facts: [], removed: {},
          combined_codes: ["T70", "T41"], template_titles: { T70: "Payment", T41: "Timing", T15: "Weight" } } } };
    await page.goto(url);
    await page.getByTitle("AI-помощник · Alt+A").click();
    const combined = page.getByRole("region", { name: "Панель AI-помощника" });
    await combined.getByText("Ответ собран из шаблонов: T70 · Payment, T41 · Timing", { exact: true }).waitFor();
    await combined.getByText("Без ответа осталось: Самовывоз", { exact: true }).waitFor();
    await combined.getByText("Подсказки: T15 · Weight", { exact: true }).waitFor();
    assert.equal(await combined.getByRole("button", { name: "Выбрать", exact: true }).count(), 0);
    assert.equal(await combined.locator(".ai-draft-body").count(), 1);
    const checked = "2026-03-01T22:04:00Z";
    item = { id: "draft", state: "ready", decision: "pending", language: "en", manager_language: "en",
      body: "Synthetic partial", manager_text: "Synthetic partial", intent: "order_status",
      policy: { kind: "template", basis: { templates: { order_partial: 1 }, rules: {}, examples: [],
        facts: [], removed: {}, order_status: { number: "572", status: "Частично получен",
          received: 2, total: 5, checked_at: checked } } } };
    await page.goto(url);
    await page.getByTitle("AI-помощник · Alt+A").click();
    const basis = page.getByRole("region", { name: "Панель AI-помощника" }).locator("details");
    await basis.getByText("На чём основан ответ").click();
    await basis.getByText(/Заказ №572 · Частично получен · Принято позиций 2 из 5/).waitFor();
    assert.equal(await basis.locator("time").getAttribute("datetime"), checked);
    assert.match(await basis.locator("time").innerText(), /07:04/);
    await checkMarketSettings(page);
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
