// Run from frontend after npm run build. All requests stay in Playwright.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

// Twelve seconds of unsigned 8-bit PCM, no external fixtures or codecs.
function recording() {
  const size = 8000 * 12;
  const bytes = Buffer.alloc(44 + size, 128);
  bytes.write("RIFF", 0);
  bytes.writeUInt32LE(36 + size, 4);
  bytes.write("WAVEfmt ", 8);
  bytes.writeUInt32LE(16, 16);
  bytes.writeUInt16LE(1, 20);
  bytes.writeUInt16LE(1, 22);
  bytes.writeUInt32LE(8000, 24);
  bytes.writeUInt32LE(8000, 28);
  bytes.writeUInt16LE(1, 32);
  bytes.writeUInt16LE(8, 34);
  bytes.write("data", 36);
  bytes.writeUInt32LE(size, 40);
  return bytes;
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(12000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    const policy = fs.readFileSync("../deploy/Caddyfile", "utf8")
      .match(/Content-Security-Policy "([^"]+)"/)[1].replace("{ocr_wasm}", "");
    const dialog = { id: "chat", name: "Test", channel_id: "test", state: "waiting_us",
      order_numbers: [], phone: "", updated_at: new Date().toISOString(), inbound_seq: 1 };
    const downloads = [];
    let revision = 0;
    await page.route("**/*", route => {
      const p = new URL(route.request().url()).pathname;
      const send = json => route.fulfill({ json });
      if (p === "/") return route.fulfill({ path: "dist/index.html", contentType: "text/html",
        headers: { "Content-Security-Policy": policy } });
      if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
      if (p.startsWith("/api/auth/")) return send({ id: "manager", name: "Test", display_name: "Test", role: "manager", csrf_token: "mock" });
      if (p === "/api/conversations") return send([dialog, { ...dialog, id: "other" }]);
      if (p === "/api/conversations/counts") return send({ all: 2, waiting_us: 2 });
      if (p === "/api/conversations/chat/messages") {
        revision++;
        return send(["a", "b"].map(id => ({
          id, kind: "audio", direction: "in", author_type: "customer", status: "inbound",
          version: 1, created_at: dialog.updated_at, attachment_mime: "audio/wav",
          attachment_name: id + ".wav", attachment_url: "/api/files/" + id + "-" + revision,
        })));
      }
      if (p.startsWith("/api/files/")) {
        downloads.push(p);
        if (p.startsWith("/api/files/b-") && downloads.length === 2) return route.fulfill({ status: 404 });
        return route.fulfill({ body: recording(), contentType: "audio/wav", headers: { "Cache-Control": "private, no-store" } });
      }
      if (p.endsWith("/customer")) return send({ clients: [], status: "not_found" });
      if (p.endsWith("/draft")) return send({ item: null, enabled: false });
      if (/^\/api\/conversations\/[^/]+$/.test(p)) return send({ ...dialog, id: p.split("/").pop() });
      if (p === "/api/integrations/health") return send({ warnings: [] });
      if (p === "/api/tasks") return send({ items: [], total: 0 });
      if (p === "/api/notifications") return send({ items: [], unread: 0 });
      if (p === "/health") return send({ ok: true });
      return send([]);
    });
    await page.goto("https://crm.test/");
    await page.locator('[data-dialog-id="chat"]').click();
    const box = page.locator(".crm-audio").first();
    const play = box.locator(".crm-audio-play");
    const seek = box.getByRole("slider");
    const player = await box.locator("audio").elementHandle();
    const time = () => player.evaluate(a => a.currentTime);
    const paused = () => player.evaluate(a => a.paused);
    const refresh = async () => {
      const old = await page.locator(".crm-attachment a").first().getAttribute("href");
      await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
      await page.waitForFunction(url => document.querySelector(".crm-attachment a")?.getAttribute("href") !== url, old);
    };

    assert.equal(downloads.length, 0);
    await refresh();
    const latest = await page.locator(".crm-attachment a").first().getAttribute("href");
    await play.click();
    await page.waitForFunction(a => a.currentTime > 5.2, player);
    assert.deepEqual(downloads, [latest]);
    assert.ok(revision >= 3);
    await play.click();
    assert.ok(await paused());
    const stopped = await time();
    await refresh();
    assert.equal(await time(), stopped);

    const r = await seek.boundingBox();
    await seek.click({ position: { x: r.width * 0.75, y: r.height / 2 } });
    assert.ok(Math.abs((await time()) - 9) < 0.6);
    await page.mouse.down();
    await page.mouse.move(r.x + r.width * 0.25, r.y + r.height / 2, { steps: 6 });
    await page.mouse.up();
    assert.ok(Math.abs((await time()) - 3) < 0.6);
    await page.mouse.wheel(0, -100);
    await page.waitForFunction(a => a.currentTime > 7.4 && a.currentTime < 8.6, player);
    assert.ok(await paused());
    await play.click();
    await page.waitForFunction(a => a.ended && a.currentTime === a.duration, player);
    assert.equal(downloads.length, 1);
    await play.click();
    await page.waitForFunction(a => !a.paused && a.currentTime < 2, player);
    const second = page.locator(".crm-audio").last();
    await second.locator(".crm-audio-play").click();
    await second.getByRole("alert").waitFor();
    assert.ok(await paused());
    await second.locator(".crm-audio-play").click();
    const next = await second.locator("audio").elementHandle();
    await page.waitForFunction(a => a.currentTime > 0, next);
    await page.locator('[data-dialog-id="other"]').click();
    await page.waitForFunction(a => !a.isConnected && a.paused && !a.src, next);
    assert.deepEqual(errors, []);
    console.log("Dialog audio passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
