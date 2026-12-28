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
    const historyQueries = [], limitUpdates = [];
    const historyItem = {
      id: 80, request_id: "abc0123456789def", source: "public", part_number: "ABCDE12345", brand: "KIA",
      proxy_id: 3, operation: "stores", page: 4, attempt: 2, phase: "request",
      http_status: 200, result: "blocked", reason: "black_y",
      started_at: 1700000000, finished_at: 1700000001.25, duration_ms: 1250,
    };
    const checked = [];
    let releaseFirst, releaseRefresh;
    const firstResponse = new Promise(resolve => { releaseFirst = resolve; });
    const refreshResponse = new Promise(resolve => { releaseRefresh = resolve; });
    let active = 0, peak = 0, scenario = "full", timestamp = 1700000000;
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    const data = {
      proxies: Array.from({ length: 20 }, (_, i) => ({
        id: i + 1, revision: i + 7, name: "Прокси " + (i + 1), endpoint: "test.invalid:" + (8000 + i),
        health: "ok", checked_at: 1699999900, last_at: 1699999900,
        reason: "five_failures", last: "blocked", failures: 5, per_minute: 3,
        average_ms: 340, samples: 20, check_ms: null, failed: 5, total: 27, ok: 20, interrupted: 2, busy: false,
      })),
      capacity: 20, pending: 0,
      limits: { revision: 1, max_concurrent: 2, global_interval_seconds: 1, proxy_interval_seconds: 1 },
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
      if (p === "/api/admin/proxies" && req.method() === "GET") {
        if (scenario === "late") await refreshResponse;
        if (scenario === "legacy") return send({ ...data, limits: undefined });
        return send(data);
      }
      if (p === "/api/admin/proxies/limits") {
        assert.equal(req.method(), "PUT");
        assert.equal(req.headers()["x-csrf-token"], "mock");
        const next = req.postDataJSON();
        limitUpdates.push(next);
        if (scenario === "conflict") {
          data.limits = { ...data.limits, revision: 3, max_concurrent: 5 };
          return route.fulfill({ status: 409, json: { detail: "Настройки изменились" } });
        }
        assert.equal(next.revision, data.limits.revision);
        data.limits = { ...next, revision: next.revision + 1 };
        data.dispatcher.interval = next.global_interval_seconds;
        return send(data.limits);
      }
      if (p === "/api/admin/proxies/history") {
        assert.equal(req.method(), "GET");
        const q = Object.fromEntries(new URL(req.url()).searchParams);
        historyQueries.push(q);
        if (q.source === "service")
          return route.fulfill({ status: 503, json: { detail: "unavailable" } });
        if (q.part_number) return send({ items: [], next_before: null, dropped: 0 });
        if (q.request_id) return send({ items: [historyItem,
          { ...historyItem, id: 79, result: "ok", reason: null, phase: "warmup" }
        ], next_before: null, dropped: 0 });
        if (q.before) return send({ items: [{
          ...historyItem, id: 60, source: "bulk", operation: "availability", phase: "cache",
          proxy_id: null, http_status: null, page: 1, attempt: 0, result: "ok", reason: null,
        }], next_before: null, dropped: 1 });
        return send({ items: [historyItem], next_before: 80, dropped: 0 });
      }
      const check = /^\/api\/admin\/proxies\/(\d+)\/check$/.exec(p);
      if (check) {
        const id = Number(check[1]);
        checked.push(id);
        peak = Math.max(peak, ++active);
        const row = data.proxies[id - 1];
        assert.equal(req.method(), "POST");
        assert.equal(req.headers()["x-csrf-token"], "mock");
        assert.deepEqual(req.postDataJSON(), { revision: row.revision });
        if (scenario === "parallel" && id === 1) {
          // The first response arrives last and still has the old values for the other rows.
          const snapshot = structuredClone(data);
          Object.assign(snapshot.proxies[0], { health: "blocked", checked_at: ++timestamp, last_at: timestamp });
          await firstResponse;
          --active;
          Object.assign(row, snapshot.proxies[0]);
          return send(snapshot);
        }
        await new Promise(resolve => setTimeout(resolve, 12));
        --active;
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
        const reset = /^\/api\/admin\/proxies\/(\d+)\/reset-counters$/.exec(p);
        if (reset) {
          const row = data.proxies[Number(reset[1]) - 1];
          Object.assign(row, {
            revision: row.revision + 1,
            total: 0, ok: 0, failed: 0, interrupted: 0, failures: 0, per_minute: 0, average_ms: null, samples: 0,
          });
          return send(data);
        }
        Object.assign(data.dispatcher, { paused: false, reason: "", paused_at: null });
        return send(data);
      }
      return send([]);
    });
    await page.goto("http://localhost/administration/proxies");
    const button = name => page.getByRole("button", { name, exact: true });
    const confirm = button("Подтвердить восстановление доступа");
    await confirm.waitFor();
    assert.equal(historyQueries.length, 0);
    await button("История запросов прокси №3").click();
    const history = page.getByRole("dialog");
    const table = history.getByRole("table", { name: "События MOBIS" });
    await table.getByText("HTTP 200 · MOBIS вернул black=Y").waitFor();
    assert.deepEqual(historyQueries.at(-1), { proxy_id: "3", limit: "50" });
    for (const text of ["1С / внешний API", "Доступ заблокирован", "Стр. 4 · попытка 2", "01:13:20", "01:13:21"])
      await table.getByText(text).first().waitFor();
    await button("Цепочка запроса " + historyItem.request_id).click();
    await table.getByText("Прогрев сессии").waitFor();
    assert.deepEqual(historyQueries.at(-1), { request_id: historyItem.request_id, limit: "50" });
    await button("К списку").click();
    await button("Старее").click();
    await table.getByText("Без отправки HTTP").waitFor();
    await history.getByText(/Пропущено событий/).waitFor();
    assert.deepEqual(historyQueries.at(-1), { proxy_id: "3", limit: "50", before: "80" });
    assert.equal(await button("Старее").isDisabled(), true);
    await button("Новее").click();
    await table.getByText("Прокси №3").waitFor();
    await button("Закрыть историю").click();
    await button("История запросов").click();
    await table.waitFor();
    assert.deepEqual(historyQueries.at(-1), { limit: "50" });
    const previousRequests = historyQueries.length;
    await history.getByLabel("Артикул", { exact: true }).fill("invalid/part");
    await button("Показать").click();
    await history.getByText(/латинские буквы/).waitFor();
    assert.equal(historyQueries.length, previousRequests);
    await history.getByLabel("Артикул", { exact: true }).fill("Q-512");
    await history.getByRole("combobox", { name: "Источник", exact: true }).selectOption("bulk");
    await history.getByRole("combobox", { name: "Операция", exact: true }).selectOption("price");
    await history.getByRole("combobox", { name: "Результат", exact: true }).selectOption("error");
    await history.getByRole("combobox", { name: "Этап", exact: true }).selectOption("http");
    await history.getByLabel("С (МСК)").fill("2026-12-28T15:00");
    await history.getByLabel("По (МСК)").fill("2026-12-28T14:30");
    await button("Показать").click();
    await history.getByText(/Начало периода/).waitFor();
    await history.getByLabel("С (МСК)").fill("2026-12-28T14:00");
    await button("Показать").click();
    await history.getByText(/Запросов по выбранным условиям нет/).waitFor();
    assert.deepEqual(historyQueries.at(-1), {
      part_number: "Q-512", source: "bulk", operation: "price", result: "error", phase: "http", limit: "50",
      since: String(Date.parse("2026-12-28T11:00:00Z") / 1000),
      until: String(Date.parse("2026-12-28T11:30:59.999Z") / 1000),
    });
    await history.getByRole("combobox", { name: "Источник", exact: true }).selectOption("service");
    await button("Показать").click();
    await history.getByText(/Не удалось загрузить историю запросов/).waitFor();
    await button("Сбросить").click();
    await table.waitFor();
    assert.deepEqual(historyQueries.at(-1), { limit: "50" });
    await page.setViewportSize({ width: 390, height: 810 });
    await table.getByText("Завершение", { exact: true }).waitFor();
    assert.equal(await history.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    await page.keyboard.press("Escape");
    await history.waitFor({ state: "hidden" });
    const settings = page.getByRole("form", { name: "Настройки запросов" });
    assert.equal(await settings.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.getByText(/Интервал 1 с на прокси/).waitFor();
    const threads = settings.getByLabel("Количество потоков");
    const globalPause = settings.getByLabel("Общая пауза, с");
    const proxyPause = settings.getByLabel("Пауза на каждом прокси, с");
    const saveLimits = button("Сохранить настройки");
    assert.equal(await threads.inputValue(), "2");
    assert.equal(await globalPause.inputValue(), "1");
    assert.equal(await proxyPause.inputValue(), "1");
    assert.equal(await saveLimits.isDisabled(), true);
    for (const [field, invalid] of [
      [threads, "21"], [threads, "1.5"], [globalPause, "0,24"], [globalPause, "1.005"],
      [proxyPause, "0.5"], [proxyPause, "11"], [proxyPause, ""],
    ]) {
      const old = await field.inputValue();
      await field.fill(invalid);
      assert.equal(await saveLimits.isDisabled(), true);
      await settings.getByRole("alert").waitFor();
      await field.fill(old);
    }
    await threads.fill("3");
    await globalPause.fill("1,25");
    await proxyPause.fill("2.50");
    // A background snapshot must update the monitor without replacing the draft.
    data.dispatcher.http_last_minute = 18;
    await button("Обновить").click();
    await page.getByText("18 за 60 с").waitFor();
    assert.equal(await threads.inputValue(), "3");
    assert.equal(await globalPause.inputValue(), "1,25");
    assert.equal(await proxyPause.inputValue(), "2.50");
    assert.equal(limitUpdates.length, 0);
    await saveLimits.click();
    await settings.getByText(/Настройки запросов сохранены/).waitFor();
    assert.deepEqual(limitUpdates, [
      { revision: 1, max_concurrent: 3, global_interval_seconds: 1.25, proxy_interval_seconds: 2.5 },
    ]);
    await page.getByText(/Интервал 2,5 с на прокси/).waitFor();
    await page.getByText(/Интервал от 1,25 с/).waitFor();
    await page.getByText(/выполняется 0 из 3/).waitFor();
    assert.equal(await saveLimits.isDisabled(), true);
    scenario = "conflict";
    data.dispatcher.http_last_minute = 17;
    await threads.fill("4");
    await saveLimits.click();
    await settings.getByText(/изменены другим администратором/).waitFor();
    assert.equal(limitUpdates[1].revision, 2);
    assert.equal(await threads.inputValue(), "4");
    assert.equal(await saveLimits.isDisabled(), true);
    await button("Принять текущие").click();
    assert.equal(await threads.inputValue(), "5");
    assert.equal(limitUpdates.length, 2);
    scenario = "full";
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

    const row = id => page.getByRole("row").filter({ has: page.getByText("Прокси " + id, { exact: true }) });
    const check = id => row(id).getByRole("button", { name: "Проверить", exact: true });
    const reset = id => row(id).getByText("Сбросить счетчики", { exact: true });
    assert.equal(await page.getByText("Сбросить счетчики", { exact: true }).count(), 20);
    scenario = "parallel";
    await Promise.all([page.waitForRequest("**/proxies/1/check"), check(1).click()]);
    assert.equal(await row(1).getByText("Проверяем…").isDisabled(), true);
    assert.equal(await reset(1).isDisabled(), true);
    assert.equal(await button("Проверить все").isDisabled(), true);
    assert.equal(await row(2).getByRole("switch").isEnabled(), true);
    assert.equal(await button("Изменить Прокси 2").isEnabled(), true);
    assert.equal(await button("Удалить Прокси 2").isEnabled(), true);
    assert.equal(await check(2).isEnabled(), true);
    await check(2).click();
    await row(2).getByText("Тайм-аут", { exact: true }).waitFor();
    await check(2).click({ trial: true });
    assert.equal(await row(1).getByText("Проверяем…").isDisabled(), true);
    assert.deepEqual(checked, [1, 2]);
    assert.equal(peak, 2);

    page.once("dialog", dialog => dialog.dismiss());
    await reset(3).click();
    assert.equal(actions.length, 1);
    await row(3).getByText("Прервано 2").waitFor();
    page.once("dialog", dialog => dialog.accept());
    await reset(3).click();
    await row(3).getByText("Успех 0 · Ошибки 0").waitFor();
    assert.deepEqual(actions[1], ["/api/admin/proxies/3/reset-counters", "POST", "mock", { revision: 9 }]);
    assert.equal(actions.length, 2);
    // A fresh GET must not mask a stale check overwriting either completed operation.
    scenario = "late";
    releaseFirst();
    await check(1).waitFor();
    await row(1).getByText("Доступ ограничен", { exact: true }).waitFor();
    await row(2).getByText("Тайм-аут", { exact: true }).waitFor();
    for (const text of ["0 всего", "Успех 0 · Ошибки 0", "0 за минуту", "Ошибок подряд 0", "5 ошибок подряд"])
      await row(3).getByText(text).waitFor();
    assert.equal(await row(3).getByText(/Прервано/).count(), 0);
    assert.equal(await row(3).getByRole("switch").isChecked(), false);
    await row(3).getByTitle("По последним 0 попыткам").getByText("—", { exact: true }).waitFor();
    await row(4).getByText("Успех 20 · Ошибки 5").waitFor();
    await row(4).getByText("Прервано 2").waitFor();
    releaseRefresh();
    checked.length = 0;
    peak = 0;
    scenario = "full";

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
    assert.equal(actions.length, 2);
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
    assert.equal(actions.length, 2);
    scenario = "legacy";
    await page.reload();
    await monitor.waitFor();
    assert.equal(await settings.count(), 0);
    assert.equal(await button("Проверить все").isDisabled(), true);
    assert.deepEqual(errors, []);
    console.log("MOBIS limits, history, monitoring, individual checks, counter reset, pause and confirmed recovery passed");
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
