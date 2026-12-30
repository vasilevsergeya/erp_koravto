// Run against a local build. Network requests for task data are intercepted.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH || undefined,
    args: ["--no-sandbox"],
  });
  const page = await browser.newPage({ viewport: { width: 1360, height: 980 } });
  page.setDefaultTimeout(7500);
  const errors = [];
  page.on("pageerror", e => { errors.push(String(e)); console.error(e.message); });
  await page.addInitScript(() => { window.WebSocket = class { close() {} send() {} addEventListener() {} }; });
  const team = [{ id: "c345", name: "Сотрудник А" }, { id: "f198", name: "Сотрудник Б" }];
  const [me, other] = team;
  const stamp = i => new Date(Date.UTC(2026, 0, 10, 4, i)).toISOString();
  const comment = (id, author, text, parent_id = null) => ({
    id, author_id: author.id, author_name: author.name, text, parent_id, created_at: stamp(+id),
    version: 1, mentions: [], attachments: [], reactions: [],
  });
  const comments = [
    comment("1", other, "Проверьте, пожалуйста, наличие у поставщика."),
    comment("2", me, "Отправил запрос. Жду подтверждения.", "1"),
    comment("3", me, "Документы к заказу готовы."),
    comment("4", other, "Поставщик подтвердил отгрузку?", "2"),
  ];
  comments[1].reactions = [{ user_id: other.id, name: other.name, emoji: "👍" }];
  const task = {
    id: "demo", code: "T-1", title: "Тестовая задача", status: { name: "В работе", color: "blue" },
    priority: "normal", created_at: stamp(0), labels: [], watchers: [], history: [], attachments: [],
    comments, comment_emoji: ["👍", "❤️", "😂", "😮", "😢", "🙏", "🤝", "👏", "🔥", "✅", "😊", "👎", "🎉", "👀", "🤔", "👌"],
  };
  const photos = ["a", "b"].map(id => ({
    id, url: "/api/fixture/" + id, name: id + ".png", mime: "image/png", size: 100,
  }));
  comments[2].attachments = [...photos, {id: "c", url: "/api/fixture/c", name: "invoice.pdf", mime: "application/pdf", size: 1024}];
  const photo = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M/wHwAF/gL+XwrgMgAAAABJRU5ErkJggg==", "base64");
  const calls = [];
  const saves = [];
  let uploads = 0;
  let failUpload = true;
  const documentFile = {id: "doc", url: "/api/fixture/doc", name: "test.pdf", size: 100};
  Object.assign(task, {
    board_id: "board", type_id: "type", status_id: "open", version: 1,
    description: "Текст", attachments: [documentFile], attachment_ids: ["doc"],
  });
  await page.route("**/tasks/T-1", async route => {
    const response = await route.fetch();
    await route.fulfill({response, headers: {...response.headers(), "Content-Security-Policy": "img-src 'self' data:"}});
  });
  await page.route("**/health", route => route.fulfill({ json: { ok: true } }));
  await page.route("**/api/**", async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const method = req.method();
    let data = [];
    if (path === "/api/auth/me" || path === "/api/auth/refresh") data = { ...me, role: "staff", csrf_token: "test", display_name: me.name };
    if (path === "/api/notifications" || path === "/api/tasks") data = { items: [], total: 0, unread: 0 };
    if (path === "/api/me/notifications") data = { preferences: {} };
    if (path.endsWith("task-filters")) data = { view: "all" };
    if (path === "/api/team") data = team;
    if (path === "/api/boards") data = [{id: "board", name: "Доска", statuses: [{...task.status, id: "open"}]}];
    if (path === "/api/task-types") data = [{id: "type", name: "Задача", active: true}];
    if ((path === "/api/tasks/demo" && method === "PATCH") || (path === "/api/tasks" && method === "POST")) {
      const body = req.postDataJSON();
      saves.push({method, body});
      Object.assign(task, body, {
        attachments: body.attachment_ids.map(id => id === "doc" ? documentFile :
          {id, url: "/api/fixture/" + id, name: id + ".png", size: 100}).reverse(),
      });
      return route.fulfill({ json: task });
    }
    if (path === "/api/tasks-config") data = { timezone: "Asia/Seoul" };
    if (path === "/api/tasks/T-1" || path === "/api/tasks/demo") data = task;
    if (path.includes("/conversations/") && path.endsWith("/images")) errors.push("Fetched dialog images for a task");
    if (path.startsWith("/api/fixture/")) return route.fulfill({ contentType: "image/png", body: photo });
    if (path === "/api/task-uploads") {
      if (req.postDataBuffer().includes(Buffer.from("image/png"))) {
        if (uploads === 1 && failUpload) {
          failUpload = false;
          return route.fulfill({status: 400, json: {detail: "Повторите загрузку"}});
        }
        data = {id: "png" + ++uploads, filename: "image.png", size: 100};
      } else data = {id: "sheet", filename: "test.xls", size: 100};
    }
    if (path.startsWith("/api/tasks/demo/comments")) {
      const body = method === "DELETE" ? {} : req.postDataJSON();
      calls.push({ path, method, body });
      const row = comments.find(c => c.id === path.split("/")[5]);
      if (method === "PUT") row.reactions = body.emoji ? [{ emoji: body.emoji, user_id: me.id, name: me.name }] : [];
      if (method === "PATCH") Object.assign(row, { text: body.text, edited_at: stamp(9), version: row.version + 1 });
      if (method === "DELETE") Object.assign(row, {deleted: true, text: "", reactions: [], attachments: []});
      if (method === "POST") {
        const created = comment(String(comments.length + 1), me, body.text, body.parent_id);
        if (body.attachment_ids.length) created.attachments = [{ id: "sheet", name: "test.xls", mime: "application/vnd.ms-excel", size: 100, url: "/api/fixture/sheet" }];
        comments.push(created);
      }
      data = { ok: true };
    }
    await route.fulfill({ json: data });
  });
  try {
    await page.goto(new URL("/tasks/T-1", process.env.CRM_TEST_BASE_URL || "http://127.0.0.1:5173/").href);
    const thread = page.locator(".tc-thread");
    const find = id => thread.locator('[data-comment-id="' + id + '"]');
    const order = thread.locator("select");
    const roots = () => thread.locator(".tc-roots > li > article").evaluateAll(els => els.map(el => el.dataset.commentId));
    await find(4).waitFor();
    assert.deepEqual(await roots(), ["1", "3"]);
    assert.equal(await find(1).locator("[aria-label=Изменить],[aria-label=Удалить]").count(), 0);
    await order.selectOption("newest");
    assert.deepEqual(await roots(), ["3", "1"]);
    await order.selectOption("recentActivity");
    assert.deepEqual(await roots(), ["1", "3"]);
    await order.selectOption("oldest");
    assert.deepEqual(await roots(), ["1", "3"]);
    const screen = async name => {
      if (process.env.CRM_SCREEN_DIR) await thread.screenshot({path: process.env.CRM_SCREEN_DIR + "/" + name + ".jpg", quality: 78});
    };
    await screen("desktop");
    assert.equal(await find(3).locator("a[download]").count(), 3);
    await find(3).locator(".tc-photo").first().click();
    const viewer = page.locator("dialog.crm-image-viewer[open]");
    await viewer.locator(".gallery-frame img").waitFor({ state: "attached" });
    await viewer.getByLabel("Увеличить").click();
    await viewer.getByLabel("Повернуть вправо").click();
    await page.keyboard.press("ArrowRight");
    await viewer.getByText("b.png", {exact: true}).waitFor();
    await page.keyboard.press("Escape");
    await viewer.waitFor({state: "detached"});
    await find(1).getByLabel("Добавить реакцию").click();
    await page.locator(".tc-emojis").getByText("🤝").click();
    await find(1).locator(".tc-pill").click();
    await find(1).locator(".tc-pill").waitFor({state: "detached"});
    await find(4).getByLabel("Ответить").click();
    const reply = find(4).locator("textarea");
    await reply.fill("Подтверждаю");
    await reply.press("Control+Enter");
    await find(5).waitFor();
    assert.equal(calls.at(-1).body.parent_id, "4");
    await find(5).getByLabel("Изменить").click();
    await find(5).locator("textarea").fill("Изменённый ответ");
    await find(5).getByRole("button", {name: "Сохранить"}).click();
    await find(5).getByText("изменено", {exact: false}).first().waitFor();
    assert.equal(calls.at(-1).body.version, 1);
    const composer = thread.locator(":scope > .tc-compose");
    await composer.locator("input[type=file]").setInputFiles({name: "test.xls", mimeType: "application/vnd.ms-excel", buffer: Buffer.from("example")});
    await composer.getByRole("button", {name: "Добавить комментарий"}).click();
    await find(6).getByText("test.xls").waitFor();
    assert.deepEqual(calls.at(-1).body.attachment_ids, ["sheet"]);
    await page.setViewportSize({width: 375, height: 810});
    await find(5).getByLabel("Ответить").click();
    await screen("mobile");
    assert.ok(await thread.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "mobile overflow");
    await find(5).getByText("Отмена").click();
    page.once("dialog", dialog => dialog.accept());
    await find(2).getByLabel("Удалить").click();
    await find(2).getByText("Комментарий удалён").waitFor();
    assert.ok(await find(5).isVisible());
    // Use the real browser clipboard. No request should leave the fixture.
    await page.setViewportSize({width: 1360, height: 980});
    await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
    async function pasteImage(field) {
      await field.focus();
      await field.evaluate(async () => {
        const canvas = document.createElement("canvas");
        canvas.getContext("2d").fillRect(0, 0, 120, 80);
        const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
        await navigator.clipboard.write([new ClipboardItem({"image/png": blob})]);
      });
      await field.press("Control+v");
    }
    const edit = page.locator(".task-detail-top").getByRole("button", {name: "Изменить"});
    const form = page.locator(".task-form");
    const description = form.getByLabel("Описание", {exact: true});
    const save = form.locator(".task-actions button[type=submit]");
    const drafts = form.locator(".task-draft-file img");
    const pictures = page.locator(".task-description .tc-photo");
    await edit.click();
    await description.focus();
    await description.press("End");
    await page.evaluate(() => navigator.clipboard.writeText(" + Markdown"));
    await description.press("Control+v");
    await page.waitForFunction(() => document.querySelector(".task-form .tiptap")?.innerText === "Текст + Markdown");
    await pasteImage(description);
    await drafts.first().waitFor();
    await pasteImage(description);
    await drafts.nth(1).waitFor();
    await pasteImage(description);
    await drafts.nth(2).waitFor();
    await form.locator(".task-draft-file:has(img) button").nth(1).click();
    assert.equal(await drafts.count(), 2);
    await form.locator(".task-picture img").nth(1).waitFor();
    assert.ok((await description.innerText()).includes("Текст + Markdown"));
    await page.waitForFunction(() => Array.from(document.querySelectorAll(".task-draft-file img, .task-picture img"))
      .every(img => img.naturalWidth > 0));
    await save.click();
    await form.getByText("Повторите загрузку", {exact:false}).waitFor();
    assert.equal(saves.length, 0);
    await save.click();
    await pictures.nth(1).waitFor();
    assert.deepEqual(saves[0].body.attachment_ids, ["doc", "png1", "png2"]);
    assert.equal(saves[0].body.description, "Текст + Markdown");
    assert.equal(uploads, 2);
    assert.equal(await page.locator(".task-file-list a").count(), 1);
    await pictures.first().click();
    await viewer.getByText("png1.png", {exact: true}).waitFor();
    await page.keyboard.press("ArrowRight");
    await viewer.getByText("png2.png", {exact: true}).waitFor();
    await page.keyboard.press("Escape");
    await viewer.waitFor({state: "detached"});
    await edit.click();
    await form.locator(".task-draft-file:has(img) button").first().click();
    await save.click();
    await pictures.first().waitFor();
    assert.deepEqual(saves.at(-1).body.attachment_ids, ["doc", "png2"]);
    // Keep a decodable PNG at the front of a file of the requested byte size.
    async function pasteSizedPhoto(field, extraBytes) {
      await field.evaluate((el, { png, extraBytes }) => {
        const bytes = new Uint8Array(10 * 1024 * 1024 + extraBytes);
        bytes.set(png);
        const dt = new DataTransfer();
        dt.items.add(new File([bytes], "photo.png", {type: "image/png"}));
        el.dispatchEvent(new ClipboardEvent("paste", {clipboardData: dt, bubbles: true, cancelable: true}));
      }, { png: Array.from(photo), extraBytes });
    }
    const commentBox = composer.locator("textarea");
    await pasteSizedPhoto(commentBox, 1);
    await composer.getByText(/не больше 10 МБ/).waitFor();
    assert.equal(await composer.locator(".tc-draft-file").count(), 0);
    await pasteSizedPhoto(commentBox, 0);
    await composer.locator(".tc-draft-file").waitFor();
    await composer.locator("textarea").press("Control+Enter");
    await find(7).waitFor();
    assert.deepEqual(calls.at(-1).body.attachment_ids, ["png3"]);
    assert.equal(calls.at(-1).body.text, "");
    await page.evaluate(() => window.dispatchEvent(new CustomEvent("crm:task", {detail: {}})));
    await form.getByLabel("Заголовок").fill("Новая задача со снимком");
    await pasteSizedPhoto(description, 1);
    await form.getByText(/не больше 10 МБ/).waitFor();
    assert.equal(await drafts.count(), 0);
    await page.setViewportSize({width: 375, height: 810});
    await pasteSizedPhoto(description, 0);
    await drafts.first().waitFor();
    assert.ok(await form.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "mobile form overflow");
    await save.click();
    await pictures.first().waitFor();
    assert.equal(saves.at(-1).method, "POST");
    assert.deepEqual(saves.at(-1).body.attachment_ids, ["png4"]);
    assert.equal(saves.at(-1).body.description, "");
    assert.ok(await page.locator(".task-description").evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    console.log("PASS clipboard PNG and text, create, edit, remove, retry, limit, viewer, comment, mobile");
    assert.deepEqual(errors, []);
    console.log("PASS task thread, sorting, shared viewer, reactions, reply, edit, files, mobile, deletion");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
