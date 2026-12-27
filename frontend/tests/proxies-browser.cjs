// Run from frontend after npm run build. All requests are intercepted.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
    page.setDefaultTimeout(7500);
    const errors = [], actions = [];
    const checked = [];
    let active = 0, peak = 0, scenario = "full", timestamp = 1700000000;
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    const data = {
      proxies: Array.from({ length: 20 }, (_, i) => ({
        id: i + 1, revision: 1, name: "Прокси " + (i + 1), endpoint: "test.invalid:" + (8000 + i),
        health: "ok", checked_at: 1699999900, last_at: 1699999900,
        reason: "five_failures", last: "blocked", failures: 5, per_minute: 0,
        average_ms: 340, check_ms: null, failed: 5, total: 25, ok: 20, busy: false,
      })),
      capacity: 20, pending: 0,
      dispatcher: {
        queued: { onec: 2, ai: 3, bulk: 4, service: 1 }, active: 0, http_last_minute: 17,
        cache_hits: 301, joined: 5, paused: true, reason: "blocked",
        paused_at: 1700000000.25, retry_at: null, interval: 1,
      },
      drafts: [{
        draft_id: "one", conversation_id: "dialog", number: "C-00001", total: 150, completed: 87,
        pending: 63, state: "paused", updated_at: 1700000000, resume_at: null,
      }],
    };
    await page.route("**/*", async route => {
      const req = route.request();
      const p = new URL(req.url()).pathname;
      const send = json => route.fulfill({ json });
      if (req.isNavigationRequest()) return route.fulfill({ path: "dist/index.html", contentType: "text/html" });
      if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
      if (p.startsWith("/api/auth/")) return send({ id: "a", display_name: "Test", role: "admin", csrf_token: "mock" });
      if (p === "/api/integrations/health") return send({ warnings: [] });
      if (p === "/api/me/notifications") return send({ preferences: {} });
      if (p === "/api/tasks" || p === "/api/notifications") return send({ items: [], total: 0, unread: 0 });
      if (p === "/api/admin/proxies" && req.method() === "GET") return send(data);
      const check = /^\/api\/admin\/proxies\/(\d+)\/check$/.exec(p);
      if (check) {
        const id = Number(check[1]);
        checked.push(id);
        peak = Math.max(peak, ++active);
        await new Promise(resolve => setTimeout(resolve, 12));
        --active;
        const row = data.proxies[id - 1];
        assert.equal(req.method(), "POST");
        assert.equal(req.headers()["x-csrf-token"], "mock");
        assert.deepEqual(req.postDataJSON(), { revision: row.revision });
        if (scenario === "limited" && id === 2)
          return route.fulfill({ status: 409, json: { detail: "Прокси занят" } });
        if (scenario === "limited" && id === 3) {
          Object.assign(data.dispatcher, { manual_check_allowed: false, retry_at: timestamp + 600 });
          row.health = "rate";
        } else if (scenario === "stale") {
          return send(data);
        } else {
          row.health = id === 1 ? "blocked" : id === 2 ? "timeout" : "ok";
        }
        row.checked_at = row.last_at = ++timestamp;
        return send(data);
      }
      if (p.startsWith("/api/admin/proxies/")) {
        actions.push([p, req.method(), req.headers()["x-csrf-token"], req.postDataJSON()]);
        Object.assign(data.dispatcher, { paused: false, reason: "", paused_at: null });
        return send(data);
      }
      return send([]);
    });
    await page.goto("http://localhost/administration/proxies");
    const button = name => page.getByRole("button", { name, exact: true });
    const confirm = button("Подтвердить восстановление доступа");
    await confirm.waitFor();
    assert.equal(await button("Проверить все").isDisabled(), true);
    assert.equal(await button("Проверить").first().isDisabled(), true);
    assert.equal(await page.getByLabel("Ротация Прокси 1", { exact: true }).isDisabled(), true);
    const monitor = page.getByRole("region", { name: "Диспетчер MOBIS" });
    for (const text of ["17 за 60 с", "1С и другие внешние 2", "Массовые AI 4", "Из кэша 301", "87 из 150", "Осталось 63"])
      await monitor.getByText(text).first().waitFor();
    assert.equal(await monitor.getByRole("link").getAttribute("href"), "/?conversation=dialog");
    page.once("dialog", dialog => dialog.dismiss());
    await confirm.click();
    assert.equal(actions.length, 0);
    page.once("dialog", dialog => dialog.accept());
    await confirm.click();
    await confirm.waitFor({ state: "hidden" });
    assert.deepEqual(actions, [["/api/admin/proxies/resume", "POST", "mock", { paused_at: 1700000000.25, confirmed: true }]]);
    assert.equal(await button("Проверить все").isEnabled(), true);
    assert.equal(await page.getByLabel("Ротация Прокси 1", { exact: true }).isChecked(), false);
    Object.assign(data.dispatcher, { paused: true, reason: "rate", paused_at: 1700000010, retry_at: 1700000400 });
    await button("Обновить").click();
    await monitor.getByText(/Следующая попытка/).waitFor();
    assert.equal(await confirm.count(), 0);
    assert.equal(await button("Проверить все").isDisabled(), true);
    data.dispatcher.reason = "blocked";
    await button("Обновить").click();
    await monitor.getByText(/Подтверждение доступно с/).waitFor();
    assert.equal(await confirm.count(), 0);
    await page.setViewportSize({ width: 395, height: 810 });
    assert.equal(await monitor.evaluate(node => node.scrollWidth <= node.clientWidth), true);

    // A provider denial pauses production. A separate diagnostic may only run
    // if the server explicitly allows one. It never triggers resume or enable.
    Object.assign(data.dispatcher, { manual_check_allowed: true, retry_at: null });
    await button("Обновить").click();
    await monitor.getByText(/Ручная проверка не снимает паузу/).waitFor();
    await button("Проверить все").click();
    await page.getByText("Прокси 20 · Успешно 18 · Отказы MOBIS 1 · Ошибки 1 · Пропущено 0").waitFor();
    assert.deepEqual(checked, Array.from({ length: 20 }, (_, i) => i + 1));
    assert.equal(peak, 1);
    assert.equal(actions.length, 1);
    assert.equal(await page.getByLabel("Ротация Прокси 1", { exact: true }).isChecked(), false);
    assert.equal(await monitor.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    await monitor.getByText(/Рабочие запросы и автопроверки MOBIS приостановлены/).waitFor();
    checked.length = 0;
    scenario = "stale";
    await button("Проверить").nth(2).click();
    await page.getByText("Прокси 3 · Нет нового результата").waitFor();
    assert.deepEqual(checked, [3]);
    checked.length = 0;
    scenario = "limited";
    await button("Проверить все").click();
    await page.getByText("Прокси 20 · Успешно 0 · Отказы MOBIS 2 · Ошибки 0 · Пропущено 18").waitFor();
    assert.deepEqual(checked, [1, 2, 3]);
    assert.equal(await button("Проверить все").isDisabled(), true);
    assert.equal(await button("Проверить").first().isDisabled(), true);
    assert.equal(actions.length, 1);
    assert.deepEqual(errors, []);
    console.log("MOBIS monitoring, pause and confirmed recovery passed");
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
