// Run after npm run build. All requests are intercepted locally.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

const order = {
  id: "00000000-0000-4000-8000-000000000123", number: "INV-1001", channel: "#2050",
  client: "Test buyer", status: "Готов к отправке", project: "Channel", date: "2026-01-15T08:30:00",
  amount: "112", currency: "840", currency_name: "USD", email: "buyer@example.test",
  country: "AU", country_name: "Австралия", items: [], recipient: {}, shipping: "12", discount: "0",
  extra: "0", refunded: "0", receipt_status: "ok", supplement_status: "", supplement_amount: "0",
};
const reason = {id: "00000000-0000-4000-8000-000000000111", name: "Доплата за доставку"};
const state = {
  ...order, version: "v1", reasons: [reason], reason_id: null, reason: "", can_write: true,
  amount: "0", purpose: "", note: "", invoice_id: "", status: "", sent: false, letter_sent: false,
};

async function run() {
  const browser = await chromium.launch({executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH});
  try {
    const page = await browser.newPage({viewport: {width: 1366, height: 850}});
    const preview = [], sends = [], errors = [];
    let reads = 0;
    page.setDefaultTimeout(5000);
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(() => {window.WebSocket = class { addEventListener() {} close() {} };});
    await page.route("**/*", route => {
      const req = route.request(), p = new URL(req.url()).pathname;
      const send = (json, status = 200) => route.fulfill({ json, status });
      if (p === "/orders") return route.fulfill({path:"dist/index.html", contentType:"text/html"});
      if (p.startsWith("/assets/")) return route.fulfill({path:path.join("dist/assets", path.basename(p))});
      if (["/api/auth/me", "/api/auth/refresh"].includes(p)) return send({id:"test", role:"admin", display_name:"Tester", csrf_token:"test"});
      if (p === "/api/onec-orders") return send({total:1, orders:[order]});
      if (p === "/api/integrations/health") return send({warnings:[]});
      if (p === "/api/notifications" || p === "/api/tasks") return send({items:[],total:0,unread:0});
      const detail = "/api/onec-orders/" + order.id;
      if (p === detail) return send(order);
      if (p === detail + "/supplement") {
        reads++;
        return send(state);
      }
      if (p === detail + "/supplement/preview") {
        const input = req.postDataJSON();
        preview.push(input);
        return send({...state, ...input, reason: reason.name, token:"preview-" + preview.length,
          previous_invoice_id:state.invoice_id, letter: state.sent ? "" : "Dear buyer, <i>Test</i> " + input.amount});
      }
      if (p === detail + "/supplement/confirm") {
        sends.push(req.postDataJSON());
        if (state.sent) return send({detail:"Проверка статуса отправки"}, 504);
        Object.assign(state, preview.at(-1), {reason:reason.name, sent:true, letter_sent:true,
          status:"Отправлен", invoice_id:"INV2-SAMPLE", version:"v2"});
        Object.assign(order, {supplement_status:state.status, supplement_amount:state.amount});
        return send({message:"Счёт и письмо отправлены", warning:false});
      }
      return send([]);
    });
    const button = name => page.getByRole("button", {name, exact:true});
    const label = name => page.getByLabel(name);
    await page.goto("https://erp.example.test/orders");
    await page.getByText(order.client, {exact:true}).click();
    await button("Доплата").waitFor();
    assert.equal(reads, 0);
    await button("Доплата").click();
    await label("Причина доплаты").selectOption(reason.id);
    await label("Назначение платежа").fill("Additional shipping");
    await label("Комментарий к счёту").fill("Note");
    for (const invalid of ["0", "0,00", "-0,01", "100000000", "23.888"]) {
      await label("Сумма, USD").fill(invalid);
      assert(await button("Предпросмотр").isDisabled());
    }
    await label("Сумма, USD").fill("12,5");
    await button("Предпросмотр").click();
    await page.getByText("Dear buyer, <i>Test</i> 12.50").waitFor();
    assert.equal(await page.locator(".os-letter i").count(), 0);
    assert.deepEqual(preview[0], {reason_id:reason.id, version:"v1", amount:"12.50", purpose:"Additional shipping", note:"Note"});
    assert.equal(sends.length, 0);
    await button("Изменить").click();
    assert.equal(await label("Сумма, USD").inputValue(), "12,5");
    await button("Предпросмотр").click();
    await button("Отправить счёт и письмо").click();
    await page.getByText("Счёт и письмо отправлены").waitFor();
    assert.deepEqual(sends, [{token:"preview-2", confirmed:true, replace:false}]);
    await button("К заказу").click();
    await page.getByText(/12,50 USD · Отправлен/).waitFor();
    await page.setViewportSize({width:390,height:850});
    await button("Доплата").click();
    await page.getByText("Последний счёт · Отправлен").waitFor();
    await label("Причина доплаты").selectOption(reason.id);
    await label("Назначение платежа").fill("Extra");
    await label("Сумма, USD").fill("0.01");
    await button("Предпросмотр").click();
    await page.getByText(/Клиент получит только счёт/).waitFor();
    assert(await button("Отправить счёт").isDisabled());
    await page.getByRole("checkbox", {name:/Подтверждаю создание/}).check();
    assert(await page.locator(".os-body").evaluate(el => el.scrollWidth <= el.clientWidth));
    await button("Отправить счёт").click();
    await page.getByText(/Проверка статуса отправки/).waitFor();
    assert.equal(await button("Отправить счёт").count(), 0);
    assert.deepEqual(sends[1], {token:"preview-3", confirmed:true, replace:true});
    state.can_write = false;
    await button("Обновить из 1С").click();
    await page.getByText(/нет прав/).waitFor();
    assert.equal(sends.length, 2);
    assert.equal(await button("Предпросмотр").count(), 0);
    assert.deepEqual(errors, []);
    console.log("Order supplement checks passed");
  } finally { await browser.close(); }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
