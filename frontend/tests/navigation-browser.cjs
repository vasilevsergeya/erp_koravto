// Run from frontend after npm run build. Intercept requests in every tab.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  try {
    const origin = "http://localhost";
    const context = await browser.newContext({ viewport: { width: 1366, height: 980 } });
    context.setDefaultTimeout(7500);
    const errors = [];
    context.on("page", page => page.on("pageerror", e => errors.push(e.message)));
    await context.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    let role = "admin";
    await context.route("**/*", route => {
      const request = route.request();
      const p = new URL(request.url()).pathname;
      const send = json => route.fulfill({ json });
      if (request.isNavigationRequest()) return route.fulfill({ path: "dist/index.html", contentType: "text/html" });
      if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
      if (p.startsWith("/api/auth/")) return send({ id: role, display_name: "Test", role, csrf_token: "mock" });
      if (p === "/api/integrations/health") return send({ warnings: [] });
      if (p === "/api/onec-orders") return send({ orders: [], total: 0 });
      if (p === "/api/procurement/suppliers/refresh") return send({ items: [], defaults: {} });
      if (p === "/api/me/notifications") return send({ preferences: {} });
      if (p === "/api/tasks" || p === "/api/notifications") return send({ items: [], total: 0, unread: 0 });
      return send([]);
    });
    const page = await context.newPage();
    const nav = page.locator(".sidebar nav");
    const link = href => nav.locator('a[href="' + href + '"]');
    const heading = (tab, name) => tab.getByRole("heading", { name, exact: true, level: 1 }).waitFor();
    const openMenu = async name => {
      await nav.getByLabel(name, { exact: true }).click();
      const menu = page.getByRole("menu");
      await menu.waitFor();
      return menu;
    };
    const newTab = async (target, href, name, click) => {
      const original = page.url();
      const [tab] = await Promise.all([context.waitForEvent("page"), target.click(click)]);
      await heading(tab, name);
      assert.equal(tab.url(), origin + href);
      assert.equal(page.url(), original);
      await tab.close();
    };
    await page.goto(origin + "/orders");
    await heading(page, "Заказы");
    const direct = ["/", "/mail", "/tasks", "/orders", "/abandoned-checkouts", "/customers",
      "/notifications", "/reports/inbox", "/employees", "/reports/ai", "/assistant-training", "/settings"];
    for (const href of direct) assert.equal(await link(href).count(), 1, href);
    // Chromium owns the native menu. Its contextmenu event must reach a link uncancelled.
    await page.evaluate(() => window.addEventListener("contextmenu", event => {
      if (!event.defaultPrevented) window.contextLink = event.target.closest("a")?.href;
    }, { once: true }));
    await link("/tasks").click({ button: "right" });
    assert.equal(await page.evaluate(() => window.contextLink), origin + "/tasks");
    assert.equal(page.url(), origin + "/orders");
    await newTab(link("/tasks"), "/tasks", "Задачи", { modifiers: ["ControlOrMeta"] });
    await link("/tasks").click();
    await heading(page, "Задачи");
    assert.equal(page.url(), origin + "/tasks");
    const listTab = page.locator(".task-tabs").getByRole("button", { name: "Список", exact: true });
    await listTab.click();
    await nav.evaluate(el => { el.scrollTop = 90; });
    const offset = await nav.evaluate(el => el.scrollTop);
    await page.reload();
    await heading(page, "Задачи");
    await listTab.waitFor();
    assert.equal(await listTab.getAttribute("data-variant"), "filled");
    assert.equal(await nav.evaluate(el => el.scrollTop), offset);
    await page.goBack();
    await heading(page, "Заказы");
    await page.goForward();
    await heading(page, "Задачи");

    for (const [group, paths] of [
      ["БД", ["/nomenclature", "/database/models"]],
      ["Магазин", ["/store/settings", "/store/orders", "/store/ems"]],
      ["Отчеты", ["/reports/sales"]],
      ["Администрирование", ["/administration/proxies"]],
      ["Закупки", ["/procurement/suppliers", "/procurement/requests"]],
    ]) {
      assert.equal(await nav.getByLabel(group, { exact: true }).getAttribute("href"), paths[0], group);
      const menu = await openMenu(group);
      for (const href of paths) assert.equal(await menu.locator('a[href="' + href + '"]').count(), 1, href);
      if (group === "Закупки") await newTab(menu.locator('a[href="/procurement/suppliers"]'), paths[0], "Поставщики", { button: "middle" });
      await page.keyboard.press("Escape");
      await menu.waitFor({ state: "hidden" });
    }
    await page.getByLabel("Свернуть меню").click();
    await nav.getByLabel("Закупки", { exact: true }).press("Space");
    const purchases = page.getByRole("menu");
    await purchases.getByText("Заявка на поставку", { exact: true }).click();
    await heading(page, "Заявка на поставку");
    assert.equal(page.url(), origin + "/procurement/requests");
    await page.reload();
    await heading(page, "Заявка на поставку");
    await newTab(nav.getByLabel("Закупки", { exact: true }), "/procurement/requests", "Заявка на поставку", { modifiers: ["ControlOrMeta"] });

    assert.equal(await page.getByRole("menu").count(), 0);

    role = "staff";
    for (const href of ["/orders", "/procurement/suppliers", "/employees", "/reports/ai", "/store/settings"]) {
      await page.goto(origin + href);
      await nav.locator('a.active[href="/"]').waitFor();
      assert.equal(await link(href).count(), 0, href);
    }
    assert.equal(await nav.getByLabel("Закупки", { exact: true }).count(), 0);
    assert.equal(await nav.getByLabel("Магазин", { exact: true }).getAttribute("href"), "/store/orders");
    const store = await openMenu("Магазин");
    assert.equal(await store.locator('a[href="/store/settings"]').count(), 0);
    assert.deepEqual(errors, []);
    console.log("OK: sidebar and submenu links, new tabs, reload, history and role restrictions");
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
