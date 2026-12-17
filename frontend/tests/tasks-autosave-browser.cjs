// Run against a local build with "vite preview --port 5173". No live ERP data.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH,
  });
  const page = await browser.newPage({
    viewport: { width: 1360, height: 940 },
  });
  const failures = [];
  page.on("pageerror", (e) => failures.push(e.message));
  page.setDefaultTimeout(5800);
  await page.addInitScript(() => {
    window.WebSocket = class {
      addEventListener() {}
      close() {}
    };
  });
  const statuses = ["Очередь", "В работе", "Готово"].map((name, i) => ({
    id: "s" + i,
    name,
    terminal: i === 2,
    color: "green",
    position: i,
  }));
  const team = [
    { id: "u1", name: "Автор" },
    { id: "u2", name: "Исполнитель Б" },
  ];
  const base = {
    id: "id1",
    code: "T-1",
    number: 1,
    version: 1,
    board_id: "b",
    board_name: "Доска",
    title: "Тест",
    description: "Текст",
    description_reactions: [],
    type_id: "type",
    type_name: "Работа",
    priority: "normal",
    author_id: "u1",
    author_name: "Автор",
    assignee_id: null,
    assignee_name: "Не назначен",
    customer_id: null,
    conversation_id: null,
    due_at: null,
    due_date_only: true,
    status_id: "s0",
    status: statuses[0],
    watchers: [],
    labels: [],
    order_no: "",
    attachments: [],
    attachment_ids: [],
    created_at: "2026-01-01T10:00:00Z",
    history: [],
    comments: [],
    comment_emoji: ["👍", "🔥"],
  };
  const rows = [base];
  let serial = 0,
    active = 0,
    fail = false;
  const saves = [];
  await page.route("**/health", (route) =>
    route.fulfill({ json: { ok: true } }),
  );
  await page.route("**/api/**", async (r) => {
    const req = r.request(),
      url = new URL(req.url()),
      path = url.pathname;
    const ok = (json) => r.fulfill({ json });
    if (path.startsWith("/api/auth/"))
      return ok({
        ...team[0],
        role: "manager",
        display_name: "Автор",
        csrf_token: "test",
      });
    if (path.endsWith("task-filters")) return ok({ view: "all" });
    if (path === "/api/boards")
      return ok([{ id: "b", name: "Доска", statuses }]);
    if (path === "/api/task-types")
      return ok([{ id: "type", name: "Работа", active: true }]);
    if (path === "/api/team") return ok(team);
    if (path === "/api/tasks-config") return ok({ timezone: "Asia/Seoul" });
    if (path === "/api/notifications")
      return ok({ items: [], total: 0, unread: 0 });
    if (path === "/api/onec-orders")
      return ok({
        orders:
          url.searchParams.get("q") === "771"
            ? [
                {
                  channel: "WEB-771",
                  number: "INV-19",
                  date: "2026-02-01",
                  client: "Demo",
                },
              ]
            : [],
      });
    if (path === "/api/tasks" && req.method() === "GET")
      return ok({ items: rows, total: rows.length });
    if (path === "/api/task-uploads")
      return ok({ id: "file" + ++serial, filename: "test.xyz", size: 5 });
    if (path.startsWith("/api/tasks/") || path === "/api/tasks") {
      const row = rows.find((x) => [x.code, x.id].includes(path.split("/")[3]));
      if (req.method() === "GET") return ok(row);
      const body = req.postDataJSON();
      if (path.endsWith("/reaction")) {
        row.description_reactions = body.emoji
          ? [{ emoji: body.emoji, user_id: "u1", name: "Автор" }]
          : [];
        return ok({ ok: true });
      }
      if (fail)
        return r.fulfill({
          status: 503,
          json: { detail: "Временно недоступно" },
        });
      if (++active > 1) failures.push("Concurrent saves");
      const next = row || {
        ...base,
        id: "id2",
        code: "T-2",
        number: 2,
        version: 0,
      };
      if (!row) rows.push(next);
      if (row && body.version !== row.version) failures.push("Wrong version");
      if ("part_no" in body || "quantity" in body)
        failures.push("Legacy field");
      await new Promise((resolve) => setTimeout(resolve, 140));
      Object.assign(next, body, {
        version: next.version + 1,
        status: statuses.find(
          (s) => s.id === (body.status_id || next.status_id),
        ),
      });
      next.attachments = next.attachment_ids.map((id) => ({
        id,
        name: "test.xyz",
        url: "/api/test/" + id,
        size: 5,
      }));
      saves.push({ body, method: req.method() });
      active--;
      return ok(next);
    }
    return ok([]);
  });
  const form = page.locator(".task-form"),
    quick = page.locator(".task-quick");
  const editor = form.locator(".tiptap");
  const option = (name) => page.getByRole("option", { name, exact: true });
  const add = page.getByRole("button", { name: "Новая задача · В работе" });
  const edit = page.locator(".task-detail-top button");
  const close = page.locator(".mantine-Drawer-close");
  const waitSave = () =>
    form
      .locator(".task-draft-state")
      .getByText(/Сохранено ·/)
      .waitFor();
  try {
    await page.goto(
      new URL(
        "/tasks/",
        process.env.CRM_TEST_BASE_URL || "http://127.0.0.1:5173/",
      ).href,
    );
    await add.waitFor();
    assert.equal(await page.locator(".task-add").count(), 3);
    assert.equal(await page.locator(".task-card input").count(), 0);
    assert.ok(!(await page.locator(".task-card").innerText()).includes("—"));
    await add.click();
    assert.equal(await form.getByLabel("Статус").inputValue(), "В работе");
    assert.equal(await form.getByText(/Артикул|Количество/).count(), 0);
    await editor.fill("Черновик до заголовка");
    await page.reload();
    await add.click();
    await editor.getByText("Черновик до заголовка").waitFor();
    assert.equal(rows.length, 1);
    await form.getByLabel("Номер заказа").fill("771");
    await page.getByText(/WEB-771 · INV-19/).click();
    await editor.click();
    await editor.press("Control+a");
    await form.getByLabel("Стиль текста").selectOption("2");
    await form.getByLabel("Жирный").click();
    await form.getByLabel("Курсив").click();
    await form.getByLabel("Подчёркнутый").click();
    await form.getByLabel("Цвет текста").fill("#ff0000");
    await editor.locator("h2 strong").waitFor();
    await form.getByLabel("Заголовок").fill("Создать в работе");
    await waitSave();
    assert.equal(rows.length, 2);
    assert.equal(rows[1].status_id, "s1");
    assert.equal(rows[1].order_no, "WEB-771");
    const marks = rows[1].description_doc.content[0].content[0].marks.map(
      (m) => m.type,
    );
    for (const m of ["bold", "italic", "underline", "textStyle"])
      assert.ok(marks.includes(m), m);
    await form.getByLabel("Заголовок").fill("Обновить без кнопки");
    await form.locator(".task-actions").getByText("Закрыть").click();
    await form.waitFor({ state: "detached" });
    await page.getByText("Обновить без кнопки", { exact: true }).click();
    await page.locator(".task-description h2 strong").waitFor();
    assert.equal(saves.filter((x) => x.method === "POST").length, 1);
    for (const [label, name] of [
      ["Исполнитель", "Исполнитель Б"],
      ["Наблюдатели", "Автор"],
      ["Статус", "Готово"],
    ]) {
      const input = quick.getByLabel(label, { exact: true });
      await input.click();
      await option(name).click();
      await page.waitForFunction(
        () => !document.querySelector(".task-quick input:disabled"),
      );
    }
    assert.equal(rows[1].assignee_id, "u2");
    assert.deepEqual(rows[1].watchers, ["u1"]);
    assert.equal(rows[1].status_id, "s2");
    const reactions = page.locator(".task-description .tc-actions");
    await reactions.getByLabel("Добавить реакцию").click();
    await page.locator(".tc-emojis").getByText("🔥").click();
    await reactions.locator(".tc-pill").click();
    await reactions.locator(".tc-pill").waitFor({ state: "detached" });
    await edit.click();
    const files = Array.from({ length: 21 }, (_, i) => ({
      name: i + ".xyz",
      mimeType: "application/octet-stream",
      buffer: Buffer.from("hello"),
    }));
    const input = form.locator(".task-drafts input[type=file]");
    await input.setInputFiles(files);
    await form.locator(".task-drafts [role=alert]").waitFor();
    assert.equal(await form.locator(".task-draft-file").count(), 0);
    await input.setInputFiles(files.slice(0, 20));
    await waitSave();
    assert.equal(rows[1].attachment_ids.length, 20);
    fail = true;
    await form.getByLabel("Заголовок").fill("Локальная копия");
    await form.getByText(/Временно недоступно/).waitFor();
    await page.reload();
    await page.getByText(/Есть несохранённый черновик/).waitFor();
    fail = false;
    await edit.click();
    await waitSave();
    assert.equal(rows[1].title, "Локальная копия");
    assert.equal(serial, 20);
    await form.locator(".task-actions button[type=submit]").click();
    await close.click();
    await page
      .locator(".task-card")
      .first()
      .dragTo(page.locator(".task-column").nth(1));
    await page
      .locator(".task-column")
      .nth(1)
      .getByText("Тест", { exact: true })
      .waitFor();
    assert.deepEqual(failures, []);
    console.log(
      "PASS column creation, draft recovery, order search, heading, marks, quick edits, reactions, 20 files, offline retry, drag",
    );
  } catch (e) {
    console.error(
      failures,
      (await page.locator("body").innerText()).slice(-900),
    );
    throw e;
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
