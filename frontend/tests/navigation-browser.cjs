// Run from frontend after npm run build. Intercept requests in every tab.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

// Exact order and labels also guard against accidentally restoring excluded items.
const directories = [
  ["/nomenclature", "Номенклатура", "Артикулы не найдены"],
  ["/directories/part-types", "Типы номенклатуры", "MOBS"],
  ["/directories/brands", "Марки автомобилей", "Hyundai"],
  ["/database/models", "Модели автомобилей", "Tucson"],
  ["/directories/media", "Фотографии и схемы", "PART-900"],
  ["/customers", "Клиенты", "Клиенты пока не найдены"],
  ["/procurement/suppliers", "Поставщики", "Поставщик"],
  ["/directories/customer-types", "Типы клиентов", "Партнёр (B2B)"],
  ["/directories/customer-segments", "Сегменты клиентов", "Мелкий опт"],
  ["/directories/customer-tags", "Теги клиентов", "TestTag"],
  ["/directories/sales-channels", "Каналы продаж", "TestShop"],
  ["/directories/order-statuses", "Статусы заказов покупателей", "Тестовый статус 1С"],
  ["/directories/procurement-statuses", "Статусы закупок", "Нужна дозакупка"],
  ["/directories/request-statuses", "Статусы заявок поставщикам", "Ждём ответа"],
  ["/directories/currencies", "Валюты и курсы валют", "KRW"],
];
const groups = ["Товары и автомобили", "Контрагенты", "Продажи и закупки"];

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
      if (p === "/api/customers") return send({ items: [], total: 0 });
      if (p === "/api/nomenclature") return send({ items: [], next: null });
      if (p === "/api/nomenclature/summary") return send({ unique_articles: 0 });
      if (p === "/api/nomenclature/types") return send({ items: ["MOBS"] });
      if (p === "/api/nomenclature/models") return send({ items: [
        { brand: "Hyundai", model_code: "TL", name_en: "Tucson", name_ko: null, year: 2019 },
      ] });
      if (p === "/api/nomenclature/media") {
        const params = new URL(request.url()).searchParams;
        const images = [
          { id: 19, part_number: "PART-900", nomenclature_type: "MOBS", kind: "scheme", model_code: "TL", position: "1" },
          { id: 25, part_number: "OTHER-102", nomenclature_type: "OEM", kind: "photo", model_code: "", position: "" },
        ].filter(x => x.id > Number(params.get("after")) && x.part_number.startsWith(params.get("q") || "") &&
          (!params.get("kind") || params.get("kind") === x.kind));
        return send({ items: images.slice(0, 1), next: images.length > 1 ? images[0].id : null });
      }
      if (p === "/api/nomenclature/media/19/image" || p === "/api/nomenclature/media/25/image") return route.fulfill({
        contentType: "image/svg+xml", body: '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="24"/>',
      });
      if (p === "/api/directories/customer-tags") return send({ items: [{ name: "TestTag", count: 2 }] });
      if (p === "/api/directories/order-filters") return send({ projects: ["TestShop"], statuses: ["Тестовый статус 1С"] });
      if (p === "/api/directories/procurement-statuses") return send({ items: [
        { name: "Нужна дозакупка", description: "После отказа поставщика" },
      ] });
      if (p === "/api/directories/currencies") return send({ items: [
        { code: "USD", per_usd: "1", as_of: null }, { code: "KRW", per_usd: "1405.12", as_of: "2026-01-01" },
      ] });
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

    assert.equal(await nav.getByLabel("БД", { exact: true }).count(), 0);
    const checkDirectories = async () => {
      const menu = await openMenu("Справочники");
      const expected = role === "staff"
        ? directories.slice(0, 10).filter(([href]) => href !== "/procurement/suppliers")
        : directories;
      const links = await menu.locator("a").evaluateAll(items =>
        items.map(item => [item.getAttribute("href"), item.textContent.trim()]));
      assert.deepEqual(links, expected.map(([href, label]) => [href, label]), role);
      for (const group of groups) {
        const hidden = role === "staff" && group === "Продажи и закупки";
        assert.equal(await menu.getByText(group, { exact: true }).count(), hidden ? 0 : 1, group);
      }
      return menu;
    };
    assert.equal(await nav.getByLabel("Справочники", { exact: true }).getAttribute("href"), "/nomenclature");
    const adminMenu = await checkDirectories();
    await newTab(adminMenu.locator('a[href="/directories/brands"]'), "/directories/brands", "Марки автомобилей", { button: "middle" });
    await page.keyboard.press("Escape");
    await adminMenu.waitFor({ state: "hidden" });
    for (const [group, paths] of [
      ["Магазин", ["/store/settings", "/store/orders", "/store/ems"]],
      ["Отчеты", ["/reports/sales"]],
      ["Финансы", ["/finance/paypal"]],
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

    role = "manager";
    await page.goto(origin + "/orders");
    await heading(page, "Заказы");
    assert.equal(await nav.getByLabel("Финансы", { exact: true }).count(), 0);
    for (const [href, label, content] of directories) {
      const menu = await checkDirectories();
      await menu.locator('a[href="' + href + '"]').click();
      await menu.waitFor({ state: "hidden" });
      assert.equal(page.url(), origin + href);
      await page.locator("h1").filter({ hasText: label }).waitFor();
      await page.locator("main").getByText(content).first().waitFor();
      if (href === "/directories/media") {
        const image = page.locator('img[src*="/api/nomenclature/media/19/image"]').first();
        await image.waitFor();
        await image.evaluate(img => img.decode());
        await image.click();
        await page.getByRole("dialog").locator("img").first().waitFor();
        await page.keyboard.press("Escape");
        await page.getByRole("dialog").waitFor({ state: "hidden" });
        const gallery = page.locator("main");
        await gallery.getByRole("button", { name: "Далее" }).click();
        await gallery.getByText("OTHER-102").waitFor();
        await gallery.getByRole("button", { name: "Назад" }).click();
        await gallery.getByText("PART-900").waitFor();
        await gallery.getByLabel("Тип изображения").selectOption("photo");
        await gallery.getByText("OTHER-102").waitFor();
        await gallery.getByLabel("Поиск по артикулу").fill("part");
        await gallery.getByText("Фотографии и схемы не найдены").waitFor();
        await gallery.getByLabel("Тип изображения").selectOption("");
        await gallery.getByText("PART-900").waitFor();
      }
      if (href === "/directories/currencies") {
        const main = page.locator("main");
        await main.getByLabel("Поиск по справочнику").fill("krw");
        assert.deepEqual(await main.locator("tbody tr td:first-child").allTextContents(), ["KRW"]);
      }
    }
    await page.reload();
    await heading(page, "Валюты и курсы валют");
    await page.setViewportSize({ width: 375, height: 667 });
    const mobileMenu = await checkDirectories();
    await mobileMenu.locator('a[href="/directories/request-statuses"]').click();
    await heading(page, "Статусы заявок поставщикам");
    await page.setViewportSize({ width: 1366, height: 980 });

    role = "staff";
    await page.goto(origin + "/directories/customer-tags");
    await heading(page, "Теги клиентов");
    await checkDirectories();
    for (const href of ["/orders", "/procurement/suppliers", "/employees", "/reports/ai", "/store/settings", "/finance/paypal",
      ...directories.slice(10).map(([url]) => url)]) {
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
