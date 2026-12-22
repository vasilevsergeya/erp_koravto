const assert = require("node:assert/strict");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH,
    args: ["--no-sandbox"],
  });
  try {
    const page = await browser.newPage({
      viewport: { width: 1366, height: 768 },
    });
    await page.addInitScript(() => {
      window.WebSocket = class {
        addEventListener() {}
        close() {}
      };
    });
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    const buyer = "buyer@example.test",
      box = "sales@example.test",
      second = "second@example.test",
      onecOnly = "only-in-1c@example.test";
    const dates = [
      "2026-01-01T15:00:00Z",
      "2026-01-02T14:59:00Z",
      "2026-01-02T15:00:00Z",
    ];
    const letters = dates.map((at, i) => ({
      id: String(i),
      subject: "Тема " + i,
      at: Date.parse(at),
      text: "Письмо " + i,
      outgoing: i === 2,
      sender: { email: i === 2 ? box : buyer },
      recipients: [{ email: i === 2 ? buyer : box }],
      attachments: [],
    }));
    const identity = {name: "Покупатель", display_name: "Покупатель", state: "waiting_us", order_numbers: [],
      inbound_seq: 1, unread_count: 0, updated_at: dates[2], customer_type: "retail", is_onec_customer: true,
      client_number: "C-00123", phone_country: "US", customer_id: null, translation: {translate_outgoing: false, translation_client_language: "de"}};
    const mail = {...identity, id: "email-1", chat_type: "email", email: buyer, linked_dialogs: [{id:"wa-1", channel:"whatsapp", label:"WA"}]};
    const chat = {...identity, id: "wa-1", chat_type: "whatsapp", phone:"+12025550123", linked_dialogs:[{id:mail.id,channel:"email",label:buyer}]};
    const contactsBefore = (prototype, count) => Array.from({length: count}, (_, i) => ({
      ...prototype, id: prototype.id + "-before-" + i, linked_dialogs: [],
    }));
    const byMedium = {
      chat: [...contactsBefore(chat, 125), chat],
      email: [...contactsBefore(mail, 24), mail,
        {...mail, id: "email-2", name: second, display_name: second, email: second, linked_dialogs: []},
        {...mail, id:"email-3", name:onecOnly, display_name:onecOnly, email:onecOnly, linked_dialogs:[]}],
    };
    const draft = { id: "draft-1", state: "ready", decision: "pending", language: "en",
      manager_language: "en", manager_text: "Test draft", body: "Test draft", policy: {}, tool_calls: [] };
    let reading = "en";
    const draftSends = [];
    const offsets = [];
    const lookups = [];
    const sends = [];
    const profile = {
      name: "Alex Morgan",
      FirstName: "Alex",
      LastName: "Morgan",
      NickName: "AM",
      Company: "Example Auto Parts",
      country: "Australia",
      email: buyer,
      emails: [buyer.toUpperCase(), "orders@example.test"],
      phones: ["+61 2 5550 0100", "+61 491 570 006"],
      Default_address_address1: "25 Example Street",
      Default_address_address2: "Unit 4",
      Default_address_address3: "Building B",
      Default_address_city: "Sydney",
      Default_address_country: "Australia",
      Default_address_zip: "0200",
      Default_address_province_code: "NSW",
      Ценообразование: "Опт",
      Incoterms: "FCA",
      realizations: ["SHOP-1258"],
      orders: [
        {
          number: "SHOP-1258",
          number_1c: "00ЮН-026437",
          sales_channel_number: "WEB-2",
          amount: 248.5,
          shipping_number: "001234567890",
          project: "Интернет-магазин",
        },
      ],
    };
    await page.route("**/api/**", async (route) => {
      const url = new URL(route.request().url());
      const p = url.pathname;
      let json = [];
      if (p === "/api/auth/me" || p === "/api/auth/refresh")
        json = {
          id: "test",
          email: box,
          role: "admin",
          csrf_token: "test",
          must_change_password: false,
        };
      else if (p === "/api/me/language") json = {language:reading};
      else if (p === "/api/conversations" || p.endsWith("/position")) {
        const medium = url.searchParams.get("medium");
        const rows = byMedium[medium];
        if (p.endsWith("/position")) {
          const index = rows.findIndex((row) => row.id === p.split("/").at(-2));
          json = {position: index < 0 ? null : index};
        } else {
          const offset = Number(url.searchParams.get("offset") || 0);
          offsets.push([medium, offset]);
          json = rows.slice(offset, offset + 50);
        }
      }
      else if (p === "/api/drafts/draft-1/send") {
        draftSends.push(route.request().postDataJSON());
        json = {};
      }
      else if(p === "/api/mail/status") json = {configured:true, mailbox:box, updated_at: new Date().toISOString()};
      else if (p.endsWith("/counts")) {
        json = url.searchParams.get("medium") === "email"
          ? {all: 7, unanswered: 7, waiting_us: 4}
          : {all: 10, unanswered: 8, waiting_us: 6};
      }
      else if (p.endsWith("/draft")) json = {enabled:true, configured:true, item:p.includes("/wa-1/") ? draft : null};
      else if (p === "/api/conversations/email-1/messages") {
        if(route.request().method() === "POST") {sends.push(route.request().postDataJSON()); json = {};}
        else json = letters.map((m,i)=>({...m, mail:m, created_at:dates[i], direction:m.outgoing?"out":"in",
          author_type:m.outgoing?"user":"client", kind:"text", status:m.outgoing?"sent":"inbound", external:true}));
      } else if(p === "/api/conversations/email-1") json=mail;
      else if(p === "/api/conversations/wa-1") json=chat;
      else if (p.endsWith("/customer")) {
        lookups.push(p);
        json = {status:"matched", clients:[profile]};
      } else if (p === "/api/tasks") json = { items: [], total: 0 };
      else if (p === "/api/notifications") json = { items: [], unread: 0 };
      else if (p === "/api/integrations/health") json = { warnings: [] };
      await route.fulfill({ json });
    });
    await page.goto(
      (process.env.CRM_TEST_BASE_URL || "http://127.0.0.1:5173").replace(
        /\/$/,
        "",
      ) + "/mail",
    );
    await page.getByRole("link", {name: "Почта · 4", exact: true}).waitFor();
    await page.locator('[data-dialog-id="email-1"]').click();
    const cards = page.locator(".crm-message");
    await cards.nth(2).waitFor();
    const details = page.locator(".onec-customer-details");
    await details.getByText("Example Auto Parts").waitFor();
    await details.locator(".onec-order-toggle").first().click();
    const visible = await details.innerText();
    for(const value of ["Alex Morgan","AM","Australia","orders@example.test",...profile.phones,
      "25 Example Street","Unit 4","Building B","Sydney","NSW","0200","Опт","FCA","SHOP-1258",
      "WEB-2","00ЮН-026437","248,50","001234567890","Интернет-магазин"]) assert.ok(visible.includes(value),value);
    assert.deepEqual(await page.locator(".crm-date-separator").allTextContents(),["2 января","3 января"]);
    assert.deepEqual(await cards.locator(".crm-mail-head b").allTextContents(), ["Тема 0","Тема 1","Тема 2"]);
    const inbound = await cards.nth(1).boundingBox(), outbound = await cards.nth(2).boundingBox();
    assert.ok(outbound.x > inbound.x);
    await cards.nth(0).getByRole("button",{name:"Действия с сообщением"}).click();
    await page.getByRole("menuitem",{name:"Ответить",exact:true}).click();
    const editor = page.locator(".crm-editor textarea");
    await editor.fill("Ответ");
    await editor.press("Control+Enter");
    await page.waitForFunction(()=>document.querySelector(".crm-editor textarea")?.value==="");
    assert.equal(sends.length,1);
    assert.equal(sends[0].text,"Ответ");
    assert.equal(sends[0].target_language,"original");
    assert.equal(sends[0].quoted_message_id,"0");
    await page.locator(".crm-compose-actions").getByRole("button", {name:"Язык отправки"}).click();
    await page.getByRole("menuitem", {name:"На языке клиента · немецкий", exact:true}).click();
    await editor.fill("Test");
    await editor.press("Control+Enter");
    await page.waitForFunction(()=>document.querySelector(".crm-editor textarea")?.value==="");
    assert.equal(sends[1].target_language,"client");
    const header=page.locator(".crm-thread-header");
    assert.equal(await header.getByLabel("Клиент 1С",{exact:true}).count(),1);
    async function checkLinkedRow(id) {
      await page.waitForFunction((id) => {
        const list = document.querySelector(".crm-dialog-list");
        const row = list?.querySelector(".selected");
        return row?.dataset.dialogId === id &&
          Math.abs(row.getBoundingClientRect().top - list.getBoundingClientRect().top) <= 1;
      }, id);
      const mark = page.locator(`[data-dialog-id="${id}"] .crm-onec-mark`);
      assert.deepEqual(await mark.evaluate((node) => [
        getComputedStyle(node).color, getComputedStyle(node).backgroundColor,
      ]), ["rgb(186, 23, 23)", "rgb(255, 218, 49)"]);
    }
    await header.getByLabel("Диалог в WhatsApp",{exact:true}).click();
    await page.waitForURL("**/?conversation=wa-1");
    await checkLinkedRow(chat.id);
    assert.deepEqual(offsets.find(([medium]) => medium === "chat"), ["chat", 100]);

    // Scroll up into the preceding page, then follow the contact's mail link.
    const list = page.locator(".crm-dialog-list");
    await list.evaluate((node) => { node.scrollTop = 0; });
    await page.locator('[data-dialog-id="wa-1-before-50"]').waitFor({state:"attached"});
    await page.waitForFunction(() => document.querySelector(".crm-dialog-list").scrollTop > 2000);
    await page.setViewportSize({width: 1280, height: 600});
    const options = page.getByRole("menuitem");
    await page.locator(".crm-compose-actions").getByRole("button",{name:"Язык отправки"}).click();
    await options.first().waitFor();
    const composerLanguages = await options.allTextContents();
    assert.equal(composerLanguages.length, 23);
    assert.ok(composerLanguages.includes("На языке клиента · немецкий"));
    await page.keyboard.press("Escape");
    await page.locator(".ai-draft-toggle").click();
    const panel = page.locator(".ai-draft-panel");
    await panel.getByRole("button",{name:"Язык отправки"}).click();
    await options.first().waitFor();
    assert.deepEqual(await options.allTextContents(), composerLanguages);
    const menu = page.locator(".crm-language-menu");
    const bounds = await menu.boundingBox();
    assert.ok(bounds.y >= 0 && bounds.y + bounds.height <= 601);
    await menu.hover();
    await page.mouse.wheel(0, 1200);
    await page.waitForFunction(() => document.querySelector(".crm-language-menu")?.scrollTop > 0);
    await options.last().click();
    await panel.getByRole("button",{name:"Отправить · нидерландский"}).waitFor();
    await panel.getByRole("button",{name:"Язык отправки"}).click();
    await options.first().waitFor();
    await menu.hover();
    await page.mouse.wheel(0, 1200);
    await page.waitForFunction(() => document.querySelector(".crm-language-menu")?.scrollTop > 0);
    await page.mouse.wheel(0, -1200);
    await page.waitForFunction(() => document.querySelector(".crm-language-menu")?.scrollTop === 0);
    await page.getByRole("menuitem", {name:"На языке клиента · немецкий", exact:true}).click();
    await panel.getByRole("button",{name:"Отправить · немецкий"}).click();
    await page.waitForFunction(() => !document.querySelector(".ai-draft-panel"));
    assert.deepEqual(draftSends, [{source_language:"en", target_language:"client"}]);

    reading = "ru";
    Object.assign(draft, {policy:{kind:"template"}, manager_language:"ru", manager_text:null,
      body:"Original English template.", client_language:"de", client_text:"Deutsche Fassung."});
    await page.reload();
    await page.locator(".ai-draft-toggle").click();
    await panel.getByText("Английский эталон", {exact:true}).waitFor();
    await panel.getByText(draft.body, {exact:true}).waitFor();
    await panel.getByText(draft.client_text, {exact:true}).waitFor();
    await panel.getByRole("button",{name:"Повторить перевод"}).waitFor();
    await page.keyboard.press("Escape");

    await header.getByLabel("Диалог в почте",{exact:true}).click();
    await page.waitForURL("**/mail?conversation=email-1");
    await checkLinkedRow(mail.id);
    await cards.nth(2).waitFor();
    assert.deepEqual(errors,[]);
    console.log("Email grouping, timeline, reply composition, client details and bidirectional navigation passed.");
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
