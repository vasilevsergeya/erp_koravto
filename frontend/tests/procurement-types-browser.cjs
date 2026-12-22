// Run from frontend after npm run build. All requests are intercepted.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

const invoice = {
  id: "00000000-0000-4000-8000-000000000123",
  number: "INV-007", channel: "#7020", project: "Shopify", date: "2026-01-03T23:15:00", client: "Test", status: "Заказ принят",
  amount: "123.40", currency: "840", currency_name: "USD",
  procurement: { status: "Частично распределён", total: 12, free: 6, received: 3, reserved: 1, sent: 2 },
};
const [a, b, c, other] = ["AAA", "BBB", "CCC", "DDD"].map((name, i) => ({ code: "0" + i, name }));
const mobs = { code: "07", name: "MOBS" };
const vendors = [[a, c], [b], [], null, [other], [{ code: "mobs", name: "Mobis" }]].map((product_types, i) => ({
  id: i + 1, version: 1, name: "Vendor " + (i + 1), onec_id: "supplier-" + i,
  onec: { code: String(i + 1), product_types, phones: [], first_name: "", last_name: "", address1: "", notes: "" },
  details: { kind: "Primary", brand: "TEST", payments: 0, credits: 0, invoices: 0, refunds: 0 },
  requests: 0, received_value: 0, unpriced: 0,
}));
vendors[5].details.mobs_brands = [];
const item = ({ name, code }) => ({
  invoice: invoice.id, number: invoice.number, part: "PART-" + name, kind: name,
  type_code: code, name: "Test part", qty: 4, free: 3, reserved: 0, waiting: 0, received: 1,
  onec: 1, price: 100, pending: 0, declined: [], history: [],
});

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  page.setDefaultTimeout(6000);
  const errors = [], picks = [], saves = [], searches = [], actions = [];
  const lookups = [], supplierEdits = [];
  const extraOrders = [];
  const deletions = [];
  const promises = [];
  const draftRow = {
    id: 9, version: 4, stage: "draft", supplier_id: 1, supplier: vendors[0].name,
    header: { buyer: "Test", phone: "000", vendor: vendors[0].name, brand: "TEST" },
    day: "2026-01-02", due: "2026-01-04", owner: "Test", orders: 1, total: 1,
    asked: 3, promised: 0, refused: 0, received: 0, amount: 300, unpriced: 0,
  };
  let allowDeletion = false;
  const deleted = new Set();
  let releaseError;
  const pendingOrder = new Promise(resolve => { releaseError = resolve; });
  let doc;
  page.on("pageerror", e => errors.push(e.message));
  page.on("dialog", dialog => dialog.accept());
  try {
    await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    await page.route("**/*", async route => {
      const request = route.request();
      const {pathname: p, searchParams} = new URL(request.url());
      const send = (json, status = 200) => route.fulfill({ json, status });
      if (p === "/procurement/suppliers") return route.fulfill({ path: "dist/index.html", contentType: "text/html" });
      if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
      if (p.startsWith("/api/auth/")) return send({ id: "test", display_name: "Test", role: "manager", csrf_token: "mock" });
      if (p === "/api/me/language") return send({ language: "en" });
      if (p === "/api/procurement/suppliers/refresh") return send({
        items: vendors, defaults: { buyer: "Test", phone: "000" },
        ...(allowDeletion && { allow_request_deletion: true }),
      });
      if (p === "/api/procurement/suppliers" && request.method() === "POST") {
        const supplier = vendors[Number(searchParams.get("supplier_id")) - 1];
        const body = request.postDataJSON();
        if (!supplier || body.version !== supplier.version) return send({ detail: "Conflict" }, 409);
        supplierEdits.push(body);
        supplier.details.mobs_brands = body.mobs_brands;
        supplier.version++;
        return send({ id: supplier.id });
      }
      if (/^\/api\/procurement\/requests\/\d+\/delete$/.test(p)) {
        deletions.push({ method: request.method(), path: p, body: request.postDataJSON() });
        const id = Number(p.split("/").at(-2));
        if (!allowDeletion || deleted.has(id)) return send({ detail: "Not available" }, 409);
        if (deletions.length === 1) return send({ detail: "Не удалось удалить тестовую заявку" }, 409);
        deleted.add(id);
        return send({ id });
      }
      if (p === "/api/procurement/requests") {
        if (request.method() === "GET") return send(deleted.has(draftRow.id) ? [] : [draftRow]);
        saves.push(request.postDataJSON());
        if (saves.length === 1) return send({ detail: "Проверка сохранения" }, 409);
        const line = { ...item(a), id: 1, asked: 10, promised: 0, refused: 0, received: 0 };
        doc = { ...saves.at(-1), id: 8, version: 1, stage: "draft",
          lines: [line,
            { ...line, id: 2, invoice: "legacy", number: "INV-008" },
            { ...line, id: 3, invoice: "legacy", number: "INV-008", part: "PART-CCC" },
            { ...line, id: 4, invoice: "empty", number: "INV-009" },
            { ...line, id: 5, invoice: "unavailable", number: "INV-010" },
          ] };
        return send({ id: 8 });
      }
      if (p.startsWith("/api/onec-orders/")) {
        const id = p.split("/").pop();
        lookups.push(id);
        if (id === "unavailable") return send({ detail: "Not available" }, 404);
        return send({ id, channel: id === "legacy" ? " #8888 " : "" });
      }
      if (p === "/api/procurement/requests/8") return deleted.has(8) ? send({ detail: "Not available" }, 404) : send(doc);
      if (p === "/api/procurement/requests/8/promises" && request.method() === "POST") {
        const body = request.postDataJSON();
        promises.push(body);
        if (doc.stage !== "sent" || doc.version !== body.version) return send({ detail: "Conflict" }, 409);
        if (promises.length === 1) return send({ detail: "Ошибка сохранения ответа" }, 503);
        for (const change of body.lines) Object.assign(doc.lines.find(l => l.id === change.id), change);
        doc.version++;
        return send({ id: 8 });
      }
      if (p.startsWith("/api/procurement/requests/8/lines/")) {
        const id = Number(p.split("/").pop());
        const { version, ...body } = request.postDataJSON();
        actions.push({ id, version, ...body });
        if (doc.stage !== "sent" || doc.version !== version) return send({ detail: "Conflict" }, 409);
        Object.assign(doc.lines.find(l => l.id === id), body);
        doc.version++;
        return send({ id: 8 });
      }
      if (p === "/api/procurement/requests/8/sent" || p === "/api/procurement/requests/8/sync") {
        actions.push(p.split("/").pop());
        doc.stage = "sent";
        doc.version = 2;
        doc.status_updates = [{ number: invoice.number, state: actions.length === 1 ? "failed" : "synced",
          error: actions.length === 1 ? "Нет связи с 1С" : "" }];
        return send({ id: 8 });
      }
      if (p === "/api/procurement/orders") {
        const query = Object.fromEntries(searchParams);
        searches.push(query);
        const types = vendors[Number(query.supplier_id) - 1]?.onec.product_types || [];
        if (![a, b, c].some(type => types.includes(type))) return send({ total: 0, orders: [] });
        if (!["default", "reorder", "accepted_reorder"].includes(query.status)) {
          return send({ total: 17, orders: [{ ...invoice,
            status: query.status === "all" ? "Все" : query.status,
            number: invoice.number + "-" + query.page }] });
        }
        const retry = { ...invoice, status: "Ждем товары",
          procurement: { status: "Нужна дозакупка", total: 4, free: 1, received: 0, reserved: 0, sent: 3 } };
        if (query.status === "reorder") return send({ total: 1, orders: [retry] });
        const status = query.status === "default" ? "Готов к закупке" : "Заказ принят";
        return send({ total: 17, orders: searchParams.get("page") === "1"
          ? [retry, ...Array.from({ length: 15 }, (_, i) => ({
              ...invoice, status, id: "test-" + i, number: "00НФ-" + String(100000 - i).padStart(6, "0"),
              project: i === 0 ? "" : "Korean.parts",
              channel: i % 4 === 0 ? "" : "#" + (1001 + i), client: "Test buyer " + i,
              ...(i === 2 ? {
                client: "Very long customer name ".repeat(3), channel: "EXT-123456789012345",
                amount: "125000.00", currency: "KRW", currency_name: "", procurement: null,
              } : {}),
              ...(i === 3 ? { procurement: { ...invoice.procurement, total: 60, sent: 17, reserved: 34 } } : {}),
              ...(i === 4 ? { procurement: { ...invoice.procurement, total: 360, sent: 117, reserved: 234 } } : {}),
            }))]
          : [{ ...invoice, status, number: "INV-007-2" }] });
      }
      if (p === "/api/procurement/orders/" + invoice.id) {
        const id = Number(searchParams.get("supplier_id"));
        picks.push(id);
        const types = vendors[id - 1]?.onec.product_types || [];
        const lines = [a, b, c].filter(t => types.includes(t)).map(item);
        if (types.includes(mobs)) {
          for (const brand of vendors[id - 1].details.mobs_brands) {
            lines.push({ ...item(mobs), part: "PART-" + brand, mobs_brands: [brand] });
          }
        }
        return send({ ...invoice, lines, excluded_count: 5 - lines.length });
      }
      if (p.startsWith("/api/procurement/orders/test-")) {
        const id = p.split("/").pop();
        extraOrders.push(id);
        if (id === "test-1") {
          await pendingOrder;
          return send({ detail: "Подбор временно недоступен" }, 409);
        }
        const order = { ...invoice, id, number: "00НФ-100000", client: "Test buyer 0" };
        const line = { ...item(a), invoice: id, number: order.number };
        return send({ ...order, excluded_count: 0, lines: [
          { ...item(mobs), invoice: id, number: order.number, part: "SHARED", mobs_brands: ["Hyundai", "Kia"], qty: 7, reserved: 4, free: 2 },
          { ...line, part: "REORDER", declined: [2] },
          { ...line, part: "DECLINED", declined: [1] },
          { ...line, part: "RESERVED", reserved: 3, free: 0 },
          { ...line, part: "CLOSED", blocked: "Заказ закрыт" },
        ] });
      }
      return send({ items: [], total: 0, unread: 0 });
    });
    const text = s => page.getByText(s, { exact: true });
    const visible = s => text(s).waitFor({ state: "visible" });
    await page.goto("https://test.invalid/procurement/suppliers");
    await visible("AAA, CCC");
    await page.getByLabel("Поиск поставщика").fill("CCC");
    assert.equal(await page.locator(".pr-suppliers tbody tr").count(), 1);
    await text("Vendor 1").click();
    await page.getByRole("region", { name: "Типы номенклатуры" }).waitFor();
    await page.reload();
    const types = page.getByRole("region", { name: "Типы номенклатуры" });
    await types.getByText("CCC", { exact: true }).waitFor();
    assert.deepEqual(await types.locator("li").allTextContents(), ["AAA", "CCC"]);
    await text("Условия закупки в ERP").click();
    const modal = page.getByRole("dialog");
    await modal.getByText("Типы номенклатуры").waitFor();
    assert.deepEqual(await modal.locator(".pr-vendor-types li").allTextContents(), ["AAA", "CCC"]);
    assert.equal(await modal.getByRole("checkbox").count(), 0);
    await modal.getByText("Отмена").click();
    await modal.waitFor({ state: "hidden" });
    vendors[0].onec.product_types = [];
    await types.getByText("Обновить из 1С").click();
    await types.getByText(/Не указаны в 1С/).waitFor();
    assert.equal(await types.locator("li").count(), 0);
    vendors[0].onec.product_types = [a, c, mobs];
    await types.getByText("Обновить из 1С").click();
    await types.getByText("MOBS (Hyundai, Kia)", { exact: true }).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    assert.ok(await types.evaluate(el => el.scrollWidth <= el.clientWidth));
    const edit = text("Условия закупки в ERP");
    const hyundai = modal.getByRole("checkbox", { name: "Hyundai" });
    const kia = modal.getByRole("checkbox", { name: "Kia" });
    const saveBrands = async expected => {
      await modal.getByRole("button", { name: "Сохранить" }).click();
      await modal.waitFor({ state: "hidden" });
      assert.deepEqual(supplierEdits.at(-1).mobs_brands, expected);
      assert.equal(supplierEdits.at(-1).brand, "TEST");
    };
    await edit.click();
    assert.ok(await hyundai.isChecked() && await kia.isChecked());
    await kia.uncheck();
    await hyundai.uncheck();
    await saveBrands([]);
    await types.getByText("MOBS (поставка отключена)").waitFor();
    await page.setViewportSize({ width: 1280, height: 900 });
    await edit.click();
    assert.ok(!await hyundai.isChecked() && !await kia.isChecked());
    await hyundai.check();
    await saveBrands(["Hyundai"]);
    await types.getByText("MOBS (Hyundai)").waitFor();

    const deletePrompt = async (label, vendor) => {
      await modal.getByText("Вы уверены?", { exact: true }).waitFor();
      const message = await modal.innerText();
      assert.ok(message.includes(label) && message.includes(vendor), message);
      await modal.getByRole("button", { name: "Отмена", exact: true }).waitFor();
      await modal.getByRole("button", { name: "Удалить", exact: true }).waitFor();
    };
    const confirmDelete = modal.getByRole("button", { name: "Удалить", exact: true });
    const deleteFromList = page.getByRole("button", { name: "Удалить заявку ЗП-0009", exact: true });
    const draftLink = page.locator("tbody .pr-link").filter({ hasText: "ЗП-0009" });
    const expectedDelete = {
      method: "POST", path: "/api/procurement/requests/9/delete",
      body: { version: draftRow.version, confirmed: true },
    };
    await draftLink.waitFor();
    assert.equal(await deleteFromList.count(), 0);
    allowDeletion = true;
    await types.getByText("Обновить из 1С").click();
    await deleteFromList.click();
    await deletePrompt("ЗП-0009", "Vendor 1");
    assert.deepEqual(deletions, []);
    await confirmDelete.click();
    await modal.getByText("Не удалось удалить тестовую заявку").waitFor();
    assert.deepEqual(deletions, [expectedDelete]);
    assert.ok(await draftLink.isVisible());
    await confirmDelete.click();
    await modal.waitFor({ state: "hidden" });
    await page.getByText(/Заявок пока нет/).waitFor();
    assert.equal(await draftLink.count(), 0);
    assert.equal(await deleteFromList.count(), 0);
    assert.deepEqual(deletions, [expectedDelete, expectedDelete]);

    await text("Новая заявка").click();
    await visible("Типы товаров · AAA, CCC, MOBS (Hyundai)");
    const filter = page.getByLabel("Статус заказа в подборе");
    const list = page.locator(".pr-invoices");
    const regular = list.getByRole("button", { name: /Закупка · Частично распределён/ }).first();
    await regular.waitFor();
    assert.equal(await filter.locator(":checked").innerText(), "Готов к закупке + дозакупка");
    assert.equal(await regular.locator(".pr-invoice-status").innerText(), "Готов к закупке");
    assert.equal(await filter.inputValue(), "default");
    assert.equal(searches.at(-1).supplier_id, "1");
    assert.equal(searches.at(-1).exclude, "0");
    assert.equal(searches.at(-1).status, "default");
    assert.equal(searches.at(-1).page_size, "16");
    assert.ok(!("date_from" in searches.at(-1)) && !("date_to" in searches.at(-1)));
    assert.match(await list.locator("button").first().getAttribute("aria-label"), /Нужна дозакупка/);
    const retryCard = list.locator("button[data-reorder]");
    const rows = retryCard.locator(".pr-invoice-row");
    assert.deepEqual(await rows.nth(0).locator(":scope > *").allTextContents(), ["INV-007", "(#7020)", "03.01"]);
    assert.deepEqual(await rows.nth(1).locator(":scope > *").allTextContents(), ["Test", "(Shopify)"]);
    assert.deepEqual(await rows.nth(2).locator(":scope > *").allTextContents(), ["Ждем товары", "123,40 USD"]);
    assert.match(await retryCard.getAttribute("aria-label"), /Заказано 3 из 4 · В черновиках 0/);
    assert.equal(await regular.locator(".pr-invoice-project").count(), 0);
    assert.match(await regular.getAttribute("aria-label"), /Канал не указан/);
    assert.equal(await regular.locator(".pr-invoice-channel").count(), 0);
    assert.match(await regular.getAttribute("aria-label"), /Заказано 5 из 12 · В черновиках 1/);
    const longCard = list.getByRole("button", { name: /EXT-123456789012345/ });
    assert.match(await longCard.getAttribute("aria-label"), /125\s000,00 KRW/);
    assert.match(await longCard.getAttribute("aria-label"), /Заказано — · В черновиках —/);
    const picker = page.locator(".pr-picker");
    for (const width of [2048, 1920, 1440, 1280, 768, 390]) {
      await page.setViewportSize({ width, height: 980 });
      const grid = await list.evaluate(el => {
        const cards = [...el.querySelectorAll("button")];
        const rows = new Set(cards.map(card => card.offsetTop));
        const fourLines = cards.every(card => {
          const lines = [...card.children];
          return lines.length === 4 && new Set(lines.map(line => line.offsetTop)).size === 4 &&
            lines.every(line => line.clientHeight > 0 && line.getBoundingClientRect().right <= card.getBoundingClientRect().right);
        });
        return [cards.length, rows.size, el.scrollWidth <= el.clientWidth,
          cards.filter(card => card.offsetTop === cards[0].offsetTop).length,
          fourLines];
      });
      assert.equal(grid[0], 16);
      assert.equal(grid[2], true);
      if (width >= 1280) {
        assert.equal(grid[1], 2);
        assert.equal(grid[3], 8);
      }
      assert.equal(grid[4], true);
      assert.equal(await regular.locator(".pr-invoice-ordered > span").first().innerText(), "Заказано 5 из 12");
      assert.match(await regular.locator(".pr-invoice-drafts").innerText(), /^(В черновиках|Черн\.) 1$/);
      assert.ok(await list.locator(".pr-invoice-ordered").evaluateAll(rows => rows.every(row =>
        row.firstElementChild.offsetTop === row.lastElementChild.offsetTop &&
        [...row.children].every(field => field.scrollWidth <= field.clientWidth)
      )), `Ordered and draft counts must fit together at ${width}px`);
      const standard = list.locator("button").nth(2);
      assert.ok(await standard.locator(".pr-invoice-meta b, .pr-invoice-channel > span, time, .pr-invoice-amount").evaluateAll(
        fields => fields.length === 4 && fields.every(field => field.scrollWidth <= field.clientWidth),
      ), `Numbers, date and amount must fit at ${width}px`);
      assert.ok(await picker.evaluate(el => el.scrollWidth <= el.clientWidth));
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await regular.hover();
    await page.getByRole("tooltip").getByText(/Закупка · Частично распределён/).waitFor();
    await text("Далее").click();
    await list.getByText(/INV-007-2/).waitFor();
    assert.ok(await text("Далее").isDisabled());
    const from = page.getByLabel("Дата заказа с");
    const to = page.getByLabel("Дата заказа по");
    await from.fill("2026-01-03");
    await regular.waitFor();
    assert.equal(searches.at(-1).page, "1");
    assert.equal(searches.at(-1).date_from, "2026-01-03");
    assert.ok(!("date_to" in searches.at(-1)));
    const beforeInvalid = searches.length;
    await to.fill("2026-01-02");
    await visible("Дата начала позже даты окончания.");
    assert.equal(searches.length, beforeInvalid);
    await to.fill("2026-01-03");
    await regular.waitFor();
    assert.equal(searches.at(-1).date_to, "2026-01-03");
    assert.equal(saves.length, 0);
    const selectAll = page.getByRole("button", { name: "Выбрать все", exact: true });
    const brands = part => page.locator(".pr-part").filter({ has: text(part) }).locator(".pr-part-brands");
    const asked = part => page.getByLabel("В заявку " + part, { exact: true });
    assert.equal(await selectAll.count(), 0);
    await list.locator("button[data-reorder]").click();
    await visible("PART-AAA");
    await regular.click();
    await visible("SHARED");
    const pickTables = page.locator("section.pr-card table");
    assert.equal(await pickTables.count(), 2);
    for (const table of await pickTables.all()) {
      assert.deepEqual(await table.locator("thead th").allTextContents(), ["Деталь", "В заказе", "В заявку"]);
      for (const row of await table.locator("tbody tr").all()) {
        const cells = row.locator(":scope > td");
        assert.equal(await cells.count(), 3);
        const part = await cells.nth(0).locator(".pr-part b").innerText();
        assert.equal(await cells.nth(0).getByRole("checkbox").count(), 1);
        assert.equal(await cells.nth(1).innerText(), part === "SHARED" ? "7" : "4", part);
        assert.equal(await cells.nth(2).getByRole("spinbutton", { name: "В заявку " + part, exact: true }).count(), 1);
      }
    }
    assert.equal(await brands("PART-Hyundai").innerText(), "Hyundai");
    assert.equal(await brands("SHARED").innerText(), "Hyundai / Kia");
    assert.equal(await brands("PART-AAA").count(), 0);
    assert.equal(await selectAll.count(), 1);
    assert.equal(await text("Выбрать все позиции").count(), 0);
    assert.equal(await page.locator("section.pr-card").getByRole("button", { name: "Обновить", exact: true }).count(), 0);

    // A slow or failed third order must not lead to a partial selection.
    await Promise.all([
      page.waitForRequest(r => r.url().includes("/api/procurement/orders/test-1?")),
      list.locator("button").nth(2).click(),
    ]);
    assert.ok(await selectAll.isDisabled());
    releaseError();
    await visible("Подбор временно недоступен");
    assert.ok(await selectAll.isDisabled());
    await page.locator("section.pr-card").filter({ hasText: "Подбор временно недоступен" })
      .getByRole("button", { name: "Убрать заказ" }).click();

    // Ignore both the mode and the search string, but never pick unopened orders.
    await text("Выбрано · 0").click();
    const partSearch = page.getByPlaceholder("Артикул или название в открытых заказах");
    await partSearch.fill("not-a-match");
    await selectAll.click();
    await visible("Выбрано · 5");
    assert.equal(await partSearch.inputValue(), "");
    await text("Все позиции").click();
    for (const [part, qty] of [["PART-AAA", 3], ["PART-CCC", 3], ["PART-Hyundai", 3], ["SHARED", 2], ["REORDER", 3]]) {
      assert.equal(await asked(part).inputValue(), String(qty), part);
    }
    for (const part of ["DECLINED", "RESERVED", "CLOSED"]) {
      assert.ok(await asked(part).isDisabled(), part);
      assert.equal(await asked(part).inputValue(), "", part);
    }
    assert.deepEqual([...new Set(extraOrders)].sort(), ["test-0", "test-1"]);
    await text("Очистить подбор").click();
    await page.locator("section.pr-card").filter({ has: text("SHARED") })
      .getByRole("button", { name: "Убрать заказ" }).click();
    await text("SHARED").waitFor({ state: "hidden" });
    await filter.selectOption("reorder");
    await regular.waitFor({ state: "hidden" });
    await list.getByRole("button", { name: /Нужна дозакупка/ }).waitFor();
    assert.equal(searches.at(-1).status, "reorder");
    assert.equal(searches.at(-1).date_from, "2026-01-03");
    assert.equal(searches.at(-1).date_to, "2026-01-03");
    await filter.selectOption("Готов к закупке");
    await regular.waitFor();
    assert.equal(searches.at(-1).status, "Готов к закупке");
    assert.equal(await retryCard.count(), 0);
    await filter.selectOption("accepted_reorder");
    await retryCard.waitFor();
    assert.equal(await regular.locator(".pr-invoice-status").innerText(), "Заказ принят");
    await filter.selectOption("default");
    await list.getByText("Готов к закупке", { exact: true }).first().waitFor();
    await text("Далее").click();
    await list.getByText(/INV-007-2/).waitFor();
    await filter.selectOption("Ждем товары");
    await list.getByRole("button", { name: /Ждем товары/ }).waitFor();
    assert.equal(searches.at(-1).page, "1");
    await page.getByLabel("Заказ или клиент").fill("007");
    await Promise.all([page.waitForResponse(r => r.url().includes("q=007")), text("Найти в 1С").click()]);
    await filter.selectOption("Частично получен");
    await list.getByRole("button", { name: /Частично получен/ }).waitFor();
    assert.equal(searches.at(-1).q, "007");
    await filter.selectOption("");
    await list.getByRole("button", { name: /Все · 123,40 USD/ }).waitFor();
    assert.equal(searches.at(-1).status, "all");
    assert.equal(searches.at(-1).date_to, "2026-01-03");
    assert.equal(searches.at(-1).date_from, "2026-01-03");
    await Promise.all([
      page.waitForResponse(r => r.url().includes("status=all") && !r.url().includes("date_")),
      page.getByRole("button", { name: "Сбросить период" }).click(),
    ]);
    assert.equal(await from.inputValue(), "");
    assert.equal(await to.inputValue(), "");
    assert.equal(searches.at(-1).q, "007");
    await visible("PART-AAA");
    await filter.selectOption("Заказ принят");
    await list.getByRole("button", { name: /Заказ принят/ }).waitFor();
    assert.equal(searches.at(-1).status, "Заказ принят");
    assert.ok(searches.every(query => query.supplier_id === "1"));
    assert.equal(await list.locator("[data-reorder]").count(), 0);
    await page.locator(".pr-invoices button").first().click();
    await visible("PART-AAA");
    await visible("PART-CCC");
    assert.equal(await text("PART-BBB").count(), 0);
    await visible("PART-Hyundai");
    assert.equal(await text("PART-Kia").count(), 0);
    await visible("Скрыто позиций по типу товара или марке автомобиля · 2");
    vendors[0].details.mobs_brands = ["Kia"];
    await text("Обновить из 1С").click();
    await visible("Типы товаров · AAA, CCC, MOBS (Kia)");
    await visible("PART-Kia");
    assert.equal(await brands("PART-Kia").innerText(), "Kia");
    assert.equal(await text("PART-Hyundai").count(), 0);
    await selectAll.click();
    await visible("Выбрано · 3");
    const supplier = page.locator(".pr-fields select").first();
    await text("Далее").click();
    await list.getByText(/INV-007-2/).waitFor();
    await supplier.selectOption("2");
    await list.getByText(/INV-007-1/).waitFor();
    assert.equal(searches.at(-1).supplier_id, "2");
    assert.equal(searches.at(-1).page, "1");
    assert.equal(searches.at(-1).q, "007");
    await visible("PART-BBB");
    await visible("Выбрано · 0");
    assert.equal(await text("PART-AAA").count(), 0);
    await selectAll.click();
    await text("Сохранить черновик").click();
    await visible("Проверка сохранения");
    assert.equal(saves[0].supplier_id, 2);
    assert.deepEqual(saves[0].lines, [{ invoice: invoice.id, part: "PART-BBB", kind: "BBB", asked: 3 }]);
    await supplier.selectOption("3");
    await page.locator(".pr-type-info").getByText(/заполните/).waitFor();
    assert.equal(await page.locator(".pr-invoices").count(), 0);
    assert.ok(await text("Сохранить черновик").isDisabled());
    await supplier.selectOption("4");
    await page.locator(".pr-type-info").getByText(/обновите расширение/).waitFor();
    await supplier.selectOption("6");
    await page.locator(".pr-type-info").getByText(/Поставка MOBS отключена/).waitFor();
    assert.equal(await page.locator(".pr-invoices").count(), 0);
    assert.ok(!searches.some(query => query.supplier_id === "6") && !picks.includes(6));
    await supplier.selectOption("5");
    await page.getByText(/нет заказов с доступными позициями/).waitFor();
    assert.equal(await list.locator("button").count(), 0);
    assert.equal(searches.at(-1).supplier_id, "5");
    assert.ok(!searches.some(query => ["3", "4"].includes(query.supplier_id)));
    assert.equal(await text("PART-BBB").count(), 0);
    vendors[4].onec.product_types = [a, mobs];
    vendors[4].details.mobs_brands = [];
    await text("Обновить из 1С").click();
    await visible("Типы товаров · AAA, MOBS (поставка отключена)");
    await visible("PART-AAA");
    await list.getByText(/INV-007-1/).waitFor();
    assert.equal(await text("PART-BBB").count(), 0);
    assert.ok(!picks.includes(3) && !picks.includes(4));
    await selectAll.click();
    await filter.selectOption("Частично получен");
    await visible("Выбрано · 1");
    await text("Сохранить черновик").click();
    await visible("↳ Заказ INV-007 (#7020)");
    await text("↳ Заказ INV-008 (#8888)").nth(1).waitFor();
    await visible("↳ Заказ INV-009");
    await visible("↳ Заказ INV-010");
    assert.equal(await text("Ответ / приёмка").count(), 0);
    assert.equal(await page.locator("input.pr-promise").count(), 0);
    const deleteFromCard = page.getByRole("button", { name: "Удалить заявку", exact: true });
    await deleteFromCard.click();
    await deletePrompt("ЗП-0008", "Vendor 5");
    await modal.getByRole("button", { name: "Отмена", exact: true }).click();
    await modal.waitFor({ state: "hidden" });
    assert.deepEqual(deletions, [expectedDelete, expectedDelete]);
    await text("Отметить отправку").click();
    await page.getByText(/Нет связи с 1С/).waitFor();
    await deleteFromCard.waitFor();
    await text("Повторить синхронизацию с 1С").click();
    await page.getByText(/Переход в «Ждём товары» подтверждён/).waitFor();
    assert.deepEqual(actions, ["sent", "sync"]);
    const openAnswer = async (part, number) => {
      await page.locator("tbody").filter({ hasText: part }).locator("tr")
        .filter({ hasText: number }).getByRole("button", { name: "Ответ / приёмка" }).click();
      await modal.waitFor();
    };
    const offered = modal.getByLabel("Поставит всего, шт.");
    const refused = modal.getByLabel("Отказано, шт.");
    const received = modal.getByLabel("Фактически получено всего, шт.");
    const save = modal.getByRole("button", { name: "Сохранить" });
    const submit = async () => {
      await save.click();
      await modal.waitFor({ state: "hidden" });
    };
    await openAnswer("PART-AAA", "INV-007");
    await modal.getByText(/INV-007 \(#7020\)/).waitFor();
    await offered.fill("11");
    assert.ok(await save.isDisabled());
    await offered.fill("4");
    assert.equal(await refused.inputValue(), "6");
    await modal.getByText(/освободится 6 шт/).waitFor();
    await received.fill("5");
    assert.ok(await save.isDisabled());
    await received.fill("0");
    await submit();
    assert.deepEqual(actions.at(-1), { id: 1, version: 2, promised: 4, refused: 6, received: 0 });
    await openAnswer("PART-AAA", "INV-008");
    await modal.getByRole("button", { name: "Полный отказ" }).click();
    assert.equal(await offered.inputValue(), "0");
    assert.equal(await refused.inputValue(), "10");
    await submit();
    assert.deepEqual(actions.at(-1), { id: 2, version: 3, promised: 0, refused: 10, received: 0 });
    await openAnswer("PART-CCC", "INV-008");
    await modal.getByRole("button", { name: "Поставит всё" }).click();
    assert.equal(await refused.inputValue(), "0");
    await offered.fill("4");
    await refused.fill("2");
    await modal.getByText("Ждём ответа по 4 шт.").waitFor();
    await received.fill("1");
    await submit();
    assert.deepEqual(actions.at(-1), { id: 3, version: 4, promised: 4, refused: 2, received: 1 });

    // A single order and its part share the same edit, bounded by receipts and saved refusals.
    const footer = page.locator(".pr-foot");
    const saveReply = footer.getByRole("button", { name: "Сохранить ответ" });
    const single = page.locator("tbody").filter({ hasText: "PART-CCC" });
    const singlePart = single.locator(".pr-group input.pr-promise");
    const singleOrder = single.locator("tr:not(.pr-group) input.pr-promise");
    for (const value of ["0", "9", "2.5"]) {
      await singlePart.fill(value);
      assert.ok(await saveReply.isDisabled());
    }
    await singlePart.fill("6");
    assert.equal(await singleOrder.inputValue(), "6");
    await singleOrder.fill("3");
    assert.equal(await singlePart.inputValue(), "3");
    assert.deepEqual(await single.locator("td:nth-child(4)").allTextContents(), ["7", "7"]);
    await footer.getByRole("button", { name: "Сбросить" }).click();
    assert.equal(await singleOrder.inputValue(), "4");
    assert.deepEqual(await single.locator("td:nth-child(4)").allTextContents(), ["2", "2"]);

    await openAnswer("PART-CCC", "INV-008");
    await refused.fill("1");
    assert.ok(await save.isDisabled());
    await modal.getByRole("button", { name: "Отказ от остатка" }).click();
    assert.equal(await offered.inputValue(), "1");
    assert.equal(await received.inputValue(), "1");
    assert.equal(await refused.inputValue(), "9");
    await modal.getByText(/освободится 7 шт/).waitFor();
    await submit();
    assert.deepEqual(actions.at(-1), { id: 3, version: 5, promised: 1, refused: 9, received: 1 });
    assert.deepEqual(lookups.sort(), ["empty", "legacy", "unavailable"]);
    assert.equal(doc.stage, "sent");
    assert.equal(doc.lines[2].received, 1);

    // A shared part has calculated totals. Untouched zeroes stay pending, an explicit zero refuses all.
    const shared = page.locator("tbody").filter({ hasText: "PART-AAA" });
    const summary = shared.locator(".pr-group");
    const orderRow = number => shared.locator("tr").filter({ hasText: number });
    assert.equal(await summary.locator("input").count(), 0);
    const partial = orderRow("INV-009").locator("input.pr-promise");
    const zero = orderRow("INV-010").locator("input.pr-promise");
    await partial.fill("4");
    assert.equal(await orderRow("INV-009").locator("td").nth(3).innerText(), "6");
    assert.equal(await summary.locator("td").nth(2).innerText(), "8");
    assert.equal(await summary.locator("td").nth(3).innerText(), "22");
    await zero.press("Control+a");
    await zero.press("0");
    assert.equal(await orderRow("INV-010").locator("td").nth(3).innerText(), "10");
    assert.equal(await summary.locator("td").nth(3).innerText(), "32");
    assert.deepEqual(promises, []);
    assert.equal(doc.version, 6);
    const expectedReply = { version: 6, lines: [
      { id: 4, promised: 4, refused: 6 },
      { id: 5, promised: 0, refused: 10 },
    ] };
    await saveReply.click();
    await page.getByText("Ошибка сохранения ответа").first().waitFor();
    assert.deepEqual(promises, [expectedReply]);
    assert.equal(await partial.inputValue(), "4");
    assert.equal(doc.version, 6);
    await saveReply.click();
    await saveReply.waitFor({ state: "hidden" });
    assert.deepEqual(promises, [expectedReply, expectedReply]);
    assert.equal(doc.version, 7);
    assert.equal(await summary.locator("td").nth(3).innerText(), "32");
    assert.equal(doc.lines[2].received, 1);

    await deleteFromCard.click();
    await deletePrompt("ЗП-0008", "Vendor 5");
    const warning = (await modal.locator(".pr-delete-dialog > :not(:first-child)").allTextContents()).join(" ");
    assert.match(warning, /1С останутся без изменений/);
    assert.match(warning, /Заказ у поставщика не отменится/);
    assert.match(warning, /ответы и приёмку/);
    await modal.getByRole("button", { name: "Отмена", exact: true }).click();
    await modal.waitFor({ state: "hidden" });
    assert.deepEqual(deletions, [expectedDelete, expectedDelete]);
    await deleteFromCard.click();
    await deletePrompt("ЗП-0008", "Vendor 5");
    await confirmDelete.click();
    await modal.waitFor({ state: "hidden" });
    await visible("Новая заявка");
    await page.getByText(/Заявок пока нет/).waitFor();
    assert.equal(await deleteFromCard.count(), 0);
    assert.deepEqual(deletions, [expectedDelete, expectedDelete, {
      method: "POST", path: "/api/procurement/requests/8/delete",
      body: { version: 7, confirmed: true },
    }]);
    assert.deepEqual(errors, []);
    console.log("OK: period, 2x8 cards, channel and status, reorders and accepted orders, type search, filter, bulk pick, change, save, empty, legacy, no matches, refresh");
  } catch (error) {
    console.error(errors, picks, (await page.locator("body").innerText()).slice(-800));
    throw error;
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
