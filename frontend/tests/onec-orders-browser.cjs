// Run from frontend after npm run build. API requests use synthetic fixtures only.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const http = require("node:http");
const path = require("node:path");

const rows = Array.from({ length: 60 }, (_, i) => ({
  id: "00000000-0000-4000-8000-" + String(i + 100).padStart(12, "0"),
  number: "INV-" + (1000 + i), channel: "WEB-" + (i % 25),
  date: "2026-01-15T08:30:00", amount: (i * 3 + 9.5).toFixed(2), client: "Test buyer " + i,
  client_code: "CODE-" + i, currency_name: "USD", currency: "840",
  project: "Channel " + Math.floor(i / 25), country: "AU", country_name: "Австралия",
  status: i === 59 ? "" : "Готов к отправке",
  latest_tracking: "", latest_delivery: null, latest_fees: {},
}));
const recipient = { name: "Test Recipient", phone: "", email: "", city: "Sydney",
  street: "Example Street", postal: "2000", region: "NSW" };
const fedexRecipient = { ...recipient, phone: "1234567", email: "test@example.invalid" };
const latin = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
const digits = "0123456789";
const addressText = latin + digits + " .,/'#&+()-";
const taxText = latin + digits + " ./-";
const fedexFields = (badSender = false) => ({
  address_chars: {
    name: addressText, street: addressText, city: addressText, region: addressText,
    postal: latin + digits + " -", phone: digits + " +().-", mobile: digits + " +().-",
    email: latin + digits + "@.!#$%&'*+/=?^_`{|}~-", tax_id: taxText, registration: taxText,
    country: latin, region_code: latin, sender_postal: digits,
  },
  sender: { name: badSender ? "Test Жender" : "Test Sender", city: "Seoul", region: "",
    street: "10 Test Road", registration: "TEST-REG", phone: "123456789", mobile: "",
    postal: "04524", email: "sender@example.invalid" },
  sender_street_lines: ["10 Test Road"],
});
const item = { part: "TEST-PART", description: "Test product", kind: "MOBS", kind_name: "",
  price: "100", amount: "100", qty: "1", hs: "1111", origin: "KR", weight_kg: "1.5" };
const chat = {id: "chat-1", channel: "whatsapp", label: "Chat"};
const mail = {id: "mail-1", channel: "email", label: "First mailbox"};
rows[0].linked_dialogs = [chat, mail];
rows[26].linked_dialogs = [mail, {...mail, id: "mail-2", label: "Second mailbox"}];
rows[27].linked_dialogs = [chat];
rows[56].tracking = "EG123450067KR";
rows[57].tracking = "000987654321";
const inTransit = { status: "in_transit", label: "В пути", checked_at: "2026-01-16T12:00:00Z",
  event_at: "2026-01-16T11:30:00Z", unavailable: false };
const delivered = { ...inTransit, status: "delivered", label: "Доставлено" };
const pending = { status: "pending", label: "Ждём статус", checked_at: null, event_at: null, unavailable: false };
// FedEx was issued after EMS, but 1C still points at the older EMS receipt.
Object.assign(rows[28], {
  tracking: "EG000000028KR", delivery: delivered,
  ems_tracking: "EG000000028KR", ems_delivery: delivered, ems_sync: "conflict",
  fee_krw: "30000", fee_usd: "22.50",
  fedex_tracking: "100000000028", fedex_delivery: { ...pending, unavailable: true }, fedex_sync: "pending",
  latest_tracking: "100000000028", latest_delivery: { ...pending, unavailable: true },
});
Object.assign(rows[29], {
  fedex_tracking: "100000000029", fedex_delivery: { ...inTransit, unavailable: true },
  latest_tracking: "100000000029", latest_delivery: { ...inTransit, unavailable: true },
  latest_fees: { USD: "41.2", KRW: "54933" },
});
Object.assign(rows[30], { latest_tracking: "EG000000030KR", latest_fees: { KRW: "78000" } });
Object.assign(rows[31], { latest_tracking: "100000000031", latest_fees: { USD: "60" } });
Object.assign(rows[32], { latest_tracking: "100000000032", latest_fees: { EUR: "65" } });
const services = {
  FEDEX_INTERNATIONAL_PRIORITY: "FedEx International Priority",
  INTERNATIONAL_ECONOMY: "FedEx International Economy",
};
const catalog = {
  packaging_type: "YOUR_PACKAGING", tracking_package_write: true,
  packaging_types: [
    {code: "YOUR_PACKAGING", name: "Своя упаковка", sizes: ""},
    {code: "FEDEX_PAK", name: "FedEx Pak", sizes: "30,48 × 39,37 см"},
    {code: "FEDEX_BOX", name: "FedEx Box", sizes: ""},
  ],
};
const rates = [
  { service: "FEDEX_INTERNATIONAL_PRIORITY", name: "FedEx Priority®", amount: "106", currency: "USD" },
  { service: "INTERNATIONAL_ECONOMY", name: "FedEx Economy®", amount: "40", currency: "USD" },
  { service: "31", name: "EMS", amount: "40000", currency: "KRW", usd: "30" },
  { service: "32", name: "EMS Premium", amount: "50000", currency: "KRW", usd: "37.50" },
  { service: null, name: "FedEx Other", amount: "48", currency: "USD" },
];

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  const page = await browser.newPage({ viewport: { width: 1366, height: 850 } });
  page.setDefaultTimeout(7500);
  const errors = [], emsCalls = [], documents = [], submissions = [];
  const statusReads = [], historyReads = [], articleReads = [];
  const emsId = "00000000-0000-4000-8000-000000000001";
  const fedexId = "00000000-0000-4000-8000-000000000002";
  const lines = Array.from({length: 15}, (_, n) => ({
    part: "PART-" + (n + 1), qty: n ? 1 : 2, cents: 1000, description: "Filter " + (n + 1),
    hs: n === 4 ? "" : "842123", origin: n === 4 ? "" : "KR", grams: n === 4 ? 0 : n ? 75 : 150,
  }));
  const fedexDocs = [], fedexRequests = [], lookups = [];
  function declaration(body) {
    return { total_cents: body.customs.total_cents,
      items: body.parcel.items.map((item, i) => {
        if (!body.customs.rows[i].fitted) return { ...item, unit_usd: (item.cents / (100 * item.qty)).toFixed(6) };
        const unit = Math.round(item.cents / item.qty);
        return { ...item, unit_usd: (unit / 100).toFixed(2), rounding_cents: item.cents - unit * item.qty };
      }) };
  }
  function shippingReceipts(row) {
    if (row === rows[25]) {
      // The order detail combines both carriers. Only issued labels enter this history.
      return [
        ...documents.filter(d => d.printable).map(d => ({
          ...d, carrier: "ems", has_invoice: true, archived: d.replaced_by ? "replaced" : "",
          package_summary: "Своя упаковка · 2375 г · 40 × 25 × 16 см",
          fees: {USD: d.fee_usd, KRW: d.fee_krw},
        })),
        ...fedexDocs.map(d => ({
          ...d, carrier: "fedex", archived: d.state === "cancelled" ? "cancelled" : "",
          fees: d.id === "fed-1" ? {} : {USD: "41.2"},
        })),
      ].sort((a, b) => b.created.localeCompare(a.created));
    }
    if (!row.latest_tracking) return [];
    return ["ems", "fedex"].filter(c => row[c + "_tracking"]).map(carrier => {
      const delivery = row[carrier + "_delivery"], tracking = row[carrier + "_tracking"];
      return { id: delivery.document_id || carrier + "-sample", carrier, tracking, delivery,
        created: tracking === row.latest_tracking ? "2026-01-16T11:00:00Z" : "2026-01-16T10:00:00Z",
        archived: "", fees: {}, has_invoice: carrier === "ems" };
    }).sort((a, b) => b.created.localeCompare(a.created));
  }
  let quoteRates = rates;
  let simulateRejection = false;
  const nonDollar = costs => ({
    currency: "RUB", total: String(costs.reduce((sum, v) => sum + v / 100, 0)),
    as_of: "2026-01-15", per_usd: "100", already_usd: costs,
    source: costs.map(c => String(c / 100)), convert: costs.map(c => c / 100),
  });
  let detailReads = 0;
  let failed = false, lastParams;
  page.on("pageerror", e => errors.push(e.message));
  // Chromium may bypass page.route for download links. Serve the same inline
  // headers as the PDF endpoints so we also check the browser's download behavior.
  const files = http.createServer((req, res) => {
    res.writeHead(200, {"Content-Type": "application/pdf", "Content-Disposition": 'inline; filename="mock.pdf"'});
    res.end("%PDF-1.4\n" + req.url + "\n%%EOF");
  });
  try {
    await new Promise(resolve => files.listen(0, "127.0.0.1", resolve));
    const origin = "http://127.0.0.1:" + files.address().port;
    await page.addInitScript(() => { window.WebSocket = class { addEventListener() {} close() {} }; });
    await page.route("**/*", async route => {
      const url = new URL(route.request().url()), p = url.pathname, q = url.searchParams;
      const send = (json, status = 200) => route.fulfill({ json, status });
      if (url.origin === origin && (p.endsWith(".pdf") || p.endsWith("/pdf"))) return route.continue();
      if (p === "/api/nomenclature/shipment-items") {
        const prefix = q.get("q");
        articleReads.push(prefix);
        const items = [
          {part: "PART-1", kind: "MOBS", description: "Filter kit", cents: 1090, grams: 85, hs: "001234", origin: ""},
          {part: "PART-1", kind: "OEM", description: "Seal", cents: 235, grams: 15, hs: "401693", origin: ""},
        ];
        return send({items: items.filter(row => row.part.startsWith(prefix)), more: false});
      }
      if (p === "/api/shipment-statuses") {
        statusReads.push(route.request().postDataJSON().ids);
        if (statusReads.length === 2) return send({}, 503);
        return send({ [emsId]: { ...(statusReads.length === 1 ? inTransit : delivered), document_id: emsId } });
      }
      if (p.startsWith("/api/shipment-statuses/")) {
        const id = p.split("/")[3];
        historyReads.push(id);
        if (route.request().method() !== "GET" || p !== "/api/shipment-statuses/" + id + "/history")
          errors.push("unexpected status history request");
        if (id === fedexId) return send({ document_id: id, tracking: "100000000003", events: [
          { ...delivered, source: "poll" },
          { ...inTransit, event_at: null, source: "carrier" },
          { status: "accepted", label: "Принято", event_at: null, checked_at: "2026-01-15T12:00:00Z", source: "snapshot" },
        ] });
        if (historyReads.length === 1) return send({ document_id: id, tracking: null, events: [] });
        if (historyReads.length === 3) return send({ document_id: id, tracking: "EG000000004KR",
          events: [{...delivered, label: "Другая квитанция", source: "poll"}] });
        return send({ document_id: id, tracking: "EG000000003KR", events: [{ ...delivered, source: "poll" }] });
      }
      if (p === "/orders") return route.fulfill({ path: "dist/index.html", contentType: "text/html" });
      if (p.startsWith("/assets/")) return route.fulfill({ path: path.join("dist/assets", path.basename(p)) });
      if (["/api/auth/me", "/api/auth/refresh"].includes(p)) return send({ id: "test", role: "manager", csrf_token: "mock", display_name: "Tester", email: "test@example.test" });
      if (p === "/api/onec-orders") {
        if (failed) return send({ detail: "Нет ответа от 1С" }, 504);
        const size = Number(q.get("page_size")), start = (Number(q.get("page")) - 1) * size;
        lastParams = q;
        const field = (r, key) => key === "amount" ? Number(r.amount) : key === "country" ? r.country_name
          : key === "order" ? r.channel : r[key];
        const search = q.get("q") || "";
        const filtered = rows.filter(r => (r.number.includes(search) || r.tracking?.includes(search)) &&
          (!q.has("date_from") || r.date.slice(0, 10) >= q.get("date_from")) &&
          (!q.has("date_to") || r.date.slice(0, 10) <= q.get("date_to")) &&
          ["country", "project", "status"].every(key => !q.has(key) || field(r, key) === q.get(key)));
        const sort = q.get("sort"), dir = q.get("direction") === "asc" ? 1 : -1;
        filtered.sort((a,b) => field(a, sort) === field(b, sort) ? 0 : field(a, sort) > field(b, sort) ? dir : -dir);
        const filters = {projects: ["Channel 0","Channel 1","Channel 2"], countries: ["Австралия"], statuses: ["Готов к отправке", ""]};
        return send({ total: filtered.length, orders: filtered.slice(start, start + size), filters });
      }
      if (p.startsWith("/api/onec-orders/")) {
        const orderId = p.split("/")[3];
        const row = rows.find(r => r.id === orderId);
        const orderItems = documents[0]?.rejected_hs
          ? lines.map((row, i) => ({...item, part: row.part, ems_rejected_hs: i === 4 ? documents[0].rejected_hs : ""}))
          : [item];
        const order = { ...row, ...catalog, recipient, items: orderItems, posted: true, carrier: "EMS",
          shipping_receipts: shippingReceipts(row),
          weight_kg: "1.5", length: "20", width: "14", height: "12", shipping: "23.45",
          refunded: "0", discount: "0", extra: "0", comment: "Test note" };
        if (p.endsWith("/delivery")) {
          if (route.request().method() !== "POST" || row !== rows[25]) errors.push("wrong quote");
          return send({ order, missing: [], options: quoteRates });
        }
        detailReads++;
        return send(order);
      }
      if (p.startsWith("/api/fedex/")) {
        const sample = rows[25];
        if (!p.includes(sample.id)) errors.push("wrong FedEx invoice");
        if (route.request().method() === "POST") {
          const body = route.request().postDataJSON();
          fedexRequests.push(body);
          if (fedexDocs[0]) fedexDocs[0].state = "cancelled";
          const n = fedexRequests.length;
          fedexDocs.unshift({id: "fed-" + n, state: "ready", service: services[body.service], customs: declaration(body),
            delivery: n === 1 ? delivered : { ...pending, unavailable: true },
            tracking: String(100000000000 + n), invoice: body.invoice, duties: body.duties,
            created: new Date().toISOString(), has_invoice: true, onec_sync: "synced"});
          sample.latest_tracking = sample.fedex_tracking = fedexDocs[0].tracking;
          sample.latest_delivery = sample.fedex_delivery = fedexDocs[0].delivery;
          sample.latest_fees = n === 1 ? {} : { USD: "41.2", KRW: "54933" };
          return send(fedexDocs[0]);
        }
        if (p.endsWith("/documents")) return send(fedexDocs);
        return send({ ...sample, carrier: "EMS Premium", carrier_mismatch: true,
          ...catalog, packaging_type: fedexDocs.length ? "YOUR_PACKAGING" : "FEDEX_PAK",
          manual_invoice: fedexDocs.length ? {signature: true, letterhead: true} : null,
          current_tracking: fedexDocs[0]?.tracking || "",
          valuation: nonDollar([2000]),
          invoice_totals: {convert: {shipping: 5, total: 25}, already_usd: {shipping: 500, total: 2500}},
          services, revision: "sample",
          shipment_purposes: {SAMPLE: "Образец", SOLD: "Продажа", NOT_SOLD: "Без продажи",
            GIFT: "Подарок", REPAIR_AND_RETURN: "Ремонт и возврат", PERSONAL_EFFECTS: "Личные вещи"},
          invoice_number: "KRV26120300001234", invoice_date: "2026-12-03",
          product_ids: [{mpid: "PART-1_MOBS", nspid: "PART-1", spid: "NO"}],
          ...fedexFields(), blocked: [],
          parcel: { recipient: {...fedexRecipient, street:"Example Street\nUnit 3\nGate B"},
            gross: 120, country: fedexDocs.length ? "DZ" : "AU",
            ...(fedexDocs.length ? {length: 10, width: 10, height: 10} : {length: 0, width: 0, height: 0}),
            items: [{...lines[0], description: "GASKET & CAP & SEAL", hs: "", cents: 0}], tax_id: "" } });
      }
      if (p.startsWith("/api/ems/")) {
        emsCalls.push(p + url.search);
        if (p.startsWith("/api/ems/hs-codes/")) {
          lookups.push(p);
          if (p.endsWith("/9999")) return send({detail: "Unavailable"}, 503);
          return send(p.endsWith("/0123") ? [
            {code:"0123900000",names:["Alternative"]}, {code:"012345",names:["Rejected"]},
            {code:"0123456789",names:["Filter element"]},
          ] : []);
        }
        if (p.endsWith("/settings")) return send({ missing: [], mode: "production" });
        if (p === "/api/ems/documents") return send(documents);
        if (p === "/api/ems/region") {
          const {country, postal} = route.request().postDataJSON();
          return send({region: country === "AU" && postal === "2000" ? "NSW" : ""});
        }
        if (route.request().method() === "POST") {
          const body = route.request().postData() ? route.request().postDataJSON() : {};
          if (simulateRejection) {
            simulateRejection = false;
            documents.unshift({ id: "declined", mode: "production", state: "rejected", country: "AU",
              invoice_id: rows[25].id, rejected_hs: body.parcel.items[4].hs,
              rejected_lines: [{index: 4, part: "PART-5"}], created: new Date().toISOString() });
            return send(documents[0]);
          }
          submissions.push(body);
          if (p.endsWith("/sync-tracking")) {
            documents[0].onec_sync = "synced";
            rows[25].ems_sync = "synced";
            return send(documents[0]);
          }
          if (body.mode !== "production" || !body.confirm || !p.includes(rows[25].id)) errors.push("wrong registration");
          if (body.parcel.items?.length !== 15 || body.parcel.items[4].hs !== "012345" ||
              body.parcel.items[4].grams !== 75 || body.parcel.items[4].origin !== "DE" ||
              body.parcel.hs_code) errors.push("Incorrect declaration rows");
          Object.assign(lines[4], body.parcel.items[4]);
          const replacement = !!body.reissue_of;
          const previous_tracking = rows[25].tracking || "";
          if (previous_tracking !== (documents[0]?.tracking || "") && !body.confirm_mismatch) {
            errors.push("missing mismatch confirmation");
          }
          if (replacement) {
            if (!body.confirm_reissue || body.reissue_of !== documents[0].id) errors.push("wrong previous receipt");
            documents[0].replaced_by = "second";
          }
          const tracking = replacement ? "EG000000002KR" : "EG000000001KR";
          const delivery = replacement ? pending : inTransit;
          const previous_delivery = documents.find(doc => doc.tracking === previous_tracking)?.delivery;
          const fees = replacement ? {fee_krw:"50000", fee_usd:"37.50"} : {fee_krw:"40000", fee_usd:"30.00"};
          Object.assign(rows[25], { tracking, ems_tracking: tracking, ems_delivery: delivery,
            latest_fees: { KRW: fees.fee_krw, USD: fees.fee_usd },
            latest_tracking: tracking, latest_delivery: delivery, ems_sync: replacement ? "synced" : "pending", ...fees });
          documents.unshift({ id: replacement ? "second" : "first", mode: body.mode, options: body.parcel, state: "ready",
            has_postage_free_label: replacement,
            customs: declaration(body),
            tracking, delivery, previous_tracking, previous_delivery, ...fees, onec_sync: rows[25].ems_sync,
            number: rows[25].number, printable: true, created: new Date().toISOString() });
          return send(documents[0]);
        }
        return send({ ...rows[25], carrier: "FedEx", carrier_mismatch: true,
          current_tracking: rows[25].tracking || "",
          invoice_totals: documents.length ? {error: "Расхождение 0.01 USD"} :
            {already_usd: {shipping: 501, total: 15501}},
          valuation: !documents.length && !rows[25].tracking ? nonDollar(lines.map(l => l.cents)) : undefined,
          sender: {}, blocked: [], issues: [], revision: "sample", region_source: "geonames",
          ...catalog, tracking_package_write: false,
          parcel: { recipient, gross: 1500, length: 20, width: 14, height: 12, country: "AU", items: lines, service: "31", tax_id: "" } });
      }
      if (p === "/api/conversations" || p.startsWith("/api/conversations/")) {
        const dialog = (id) => ({ id, chat_type: id.startsWith("mail") ? "email" : "whatsapp",
          name: id, display_name: id, state: "waiting_us", phone: "", order_numbers: [],
          updated_at: "2026-01-01T10:00:00Z", inbound_seq: 1 });
        if (p === "/api/conversations") return send(q.get("medium") === "email"
          ? [dialog("mail-1"), dialog("mail-2")] : [dialog("chat-1")]);
        if (p.endsWith("/position")) return send({position: 0});
        if (p.endsWith("/counts")) return send({all: 1});
        if (p.endsWith("/customer")) return send({status: "not_found", clients: []});
        if (p.endsWith("/draft")) return send({enabled: false});
        if (/^\/api\/conversations\/[^/]+$/.test(p)) return send(dialog(p.split("/").pop()));
        return send([]);
      }
      if (p === "/api/mail/status") return send({configured: true, updated_at: new Date().toISOString()});
      if (p === "/api/me/language") return send({language: "en"});
      if (p === "/api/tasks" || p === "/api/notifications") return send({ items: [], total: 0, unread: 0 });
      return send([]);
    });
    await page.goto(origin + "/orders");
    const button = name => page.getByRole("button", { name, exact: true });
    const text = s => page.getByText(s, { exact: true });
    await text("1–25 из 60").waitFor();
    assert.equal(await page.locator(".oc-register tbody tr").count(), 25);
    await page.locator("nav").getByRole("link", { name: "Заказы", exact: true }).waitFor();
    await page.locator(".oc-pager").getByText("2", { exact: true }).click();
    await text("26–50 из 60").waitFor();
    const rowFor = i => page.locator(".oc-register tbody tr").filter({has: text("Test buyer " + i)});
    const checkTracking = async (i, tracking, label, fee) => {
      const row = rowFor(i);
      await row.locator(".oc-track .tracking-value").filter({hasText: tracking}).waitFor();
      assert.equal(await row.locator(".oc-track").count(), 1);
      assert.equal((await row.locator(".oc-track .delivery-badge").innerText()).trim(), label);
      const cell = row.locator("td").filter({has: page.locator(".oc-status")});
      assert.equal((await cell.innerText()).replace(/\s+/g, " ").trim(), [rows[i].status, tracking, label, fee].join(" "));
    };
    const jump = async (target, backTo) => {
      await page.waitForURL(origin + target);
      await page.locator(".crm-thread-header").waitFor();
      assert.equal(await page.locator(".oc-detail").count(), 0);
      await page.goBack();
      await text(backTo).waitFor();
    };
    assert.equal(await rowFor(25).locator(".oc-channels").count(), 0);
    assert.equal(await rowFor(26).locator(".oc-channels button").count(), 1);
    await rowFor(26).getByRole("button", {name:"Диалог в почте"}).click();
    await page.getByRole("menuitem", {name:"Second mailbox"}).click();
    await jump("/mail?conversation=mail-2", "26–50 из 60");
    await rowFor(27).getByRole("button", {name:"Диалог в WhatsApp"}).press("Enter");
    await jump("/?conversation=chat-1", "26–50 из 60");
    assert.equal(detailReads, 0);
    await text("Test buyer 25").click();
    await text("TEST-PART").waitFor();
    await text("Test note").waitFor();
    assert.equal(await page.locator(".oc-client-links button").count(), 0);
    assert.equal(await page.locator(".oc-received").innerText(), "—");
    assert.equal(await page.locator(".oc-complete").count(), 0);
    assert.equal(emsCalls.length, 0);
    const receipts = page.locator(".oc-detail .oc-receipt:visible");
    const toggleReceipts = page.locator(".oc-detail .oc-receipts-toggle");
    const tracks = () => receipts.locator(".tracking-value").allTextContents();
    const checkFiles = async (index, urls) => {
      const links = receipts.nth(index).locator("a[download]");
      assert.deepEqual((await links.evaluateAll(items => items.map(a => a.getAttribute("href")))).sort(), urls.sort());
    };
    const downloadFile = async (index, href) => {
      const [file] = await Promise.all([
        page.waitForEvent("download"),
        receipts.nth(index).locator(`a[download][href="${href}"]`).click(),
      ]);
      assert.equal(await fs.readFile(await file.path(), "utf8"), "%PDF-1.4\n" + href + "\n%%EOF");
    };
    const checkNoSyncRows = async () => assert.doesNotMatch(
      await page.locator(".oc-detail").innerText(), /Запись(?: FedEx| EMS)? в 1С|Трек в 1С/i);
    assert.equal(await receipts.count(), 0);
    assert.equal(await toggleReceipts.count(), 0);
    const table = page.locator(".oc-delivery");
    const rate = name => table.getByRole("radio", {name, exact: true});
    const calculate = async (choice = "EMS", carrier = choice) => {
      // On return from a receipt, the previous quote can still be visible during the click.
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith("/delivery") && r.request().method() === "POST"),
        page.getByRole("button", {name: /^(Рассчитать доставку|Повторить расчёт)$/}).click(),
      ]);
      await response.finished();
      await button("Повторить расчёт").waitFor();
      if (!choice) {
        await button("Сформировать квитанцию").waitFor();
        assert.ok(await button("Сформировать квитанцию").isDisabled());
        assert.equal(await table.getByRole("radio", {checked: true}).count(), 0);
        return;
      }
      await table.getByRole("radio", {name: choice, exact: true, checked: true}).waitFor();
      assert.equal(await table.getByRole("radio", {checked: true}).count(), 1);
      assert.ok(await button("Сформировать квитанцию " + carrier).isEnabled());
    };
    const openService = async (choice, carrier = choice) => {
      await calculate();
      if (choice !== "EMS") await rate(choice).check();
      await button("Сформировать квитанцию " + carrier).click();
    };
    const checkShipmentLayout = async carrier => {
      const form = page.locator(".shipment-form");
      const issue = form.locator(".shipment-actions").getByRole("button", {
        name: "Оформить " + carrier + " с трек-номером", exact: true,
      });
      await issue.waitFor();
      const desktop = page.viewportSize();
      for (const width of [desktop.width, 1024, 768, 390, 320]) {
        await page.setViewportSize({ width, height: desktop.height });
        const info = carrier + " at " + width;
        assert.ok(await form.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "form overflow " + info);
        assert.ok(await form.locator(".ems-scroll").evaluate(el => el.scrollWidth <= el.clientWidth + 1),
          "items overflow " + info);
        const box = await issue.boundingBox();
        assert.ok(box && box.x >= 0 && box.x + box.width <= width + 1 &&
          box.y >= 0 && box.y + box.height <= desktop.height + 1, "action outside viewport " + info);
        assert.ok(await issue.locator(".mantine-Button-label").evaluate(el =>
          el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1), "clipped action " + info);
        if (process.env.PREVIEW_DIR && (width === desktop.width || width === 390)) {
          await fs.mkdir(process.env.PREVIEW_DIR, { recursive: true });
          await page.screenshot({path: path.join(process.env.PREVIEW_DIR, "shipment-" + carrier + "-" + width + ".png")});
        }
      }
      await page.setViewportSize(desktop);
      const sender = form.locator(".shipment-meta details");
      assert.ok(!await sender.locator("p").isVisible());
      await sender.locator("summary").click();
      await sender.locator("p").waitFor();
      await sender.locator("summary").click();
      await form.getByRole("button", {name: "Выберите способ расчёта в USD"}).click();
      assert.ok(await form.locator(".shipment-valuation :focus").count(), "currency shortcut " + carrier);
    };
    const checkConfirmation = async carrier => {
      const dialog = page.locator(".shipment-dialog");
      await dialog.waitFor();
      const desktop = page.viewportSize();
      for (const width of [desktop.width, 390]) {
        await page.setViewportSize({ width, height: desktop.height });
        assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth + 1),
          "dialog overflow " + carrier + " at " + width);
        assert.equal(await dialog.locator(".shipment-confirm button").count(), 2);
      }
      await page.setViewportSize(desktop);
    };
    const checkHistory = async (carrier, inspect) => {
      const docs = page.locator(".ems-doc:visible");
      const toggle = page.getByRole("button", {name: /^Документы · /});
      assert.equal(await docs.count(), 0, carrier + " history should start collapsed");
      await toggle.click();
      await docs.first().waitFor();
      assert.equal(await toggle.getAttribute("aria-expanded"), "true");
      if (inspect) await inspect();
      await toggle.click();
      assert.equal(await docs.count(), 0, carrier + " history should close");
    };
    assert.equal(await page.locator(".oc-summary").getByRole("button", {name: /EMS|FedEx/}).count(), 0);
    assert.equal(await table.count(), 0);
    const packingFields = page.locator(".oc-packing");
    for (const width of [1366, 1024, 390, 320]) {
      await page.setViewportSize({width, height: 850});
      assert.ok(await packingFields.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "parcel overflow " + width);
      if (process.env.PREVIEW_DIR) {
        await fs.mkdir(process.env.PREVIEW_DIR, {recursive: true});
        await packingFields.screenshot({path: path.join(process.env.PREVIEW_DIR, "packing-" + width + ".png")});
      }
    }
    await page.setViewportSize({width:1366, height:850});
    await calculate();
    assert.equal(await table.getByRole("radio").count(), rates.length);
    const displayedRates = () => table.locator("tbody tr td:first-child b").allTextContents();
    assert.deepEqual(await displayedRates(), ["EMS", "EMS Premium", rates[1].name, "FedEx Other", rates[0].name]);
    assert.ok(await rate("FedEx Other").isDisabled());
    await rate("EMS Premium").check();
    await button("Сформировать квитанцию EMS Premium").waitFor();
    // The new quote replaces a manual selection and skips an even cheaper quote-only rate.
    quoteRates = rates.map(r => r === rates[1] ? {...r, amount: "9.90"} : r === rates[4] ? {...r, amount: "8"} : r);
    await calculate(rates[1].name, "FedEx");
    assert.deepEqual(await displayedRates(), ["FedEx Other", rates[1].name, "EMS", "EMS Premium", rates[0].name]);
    quoteRates = [{name: "EMS", error: "Нет доступных тарифов", service: null}];
    await calculate(null);
    assert.ok(await rate("EMS").isDisabled());
    quoteRates = [{...rates[2], amount: "102000", usd: null}, {...rates[3], usd: null}];
    await calculate("EMS Premium");
    assert.deepEqual(await displayedRates(), ["EMS Premium", "EMS"]);
    quoteRates = rates;
    await calculate();
    for (const [choice, name] of [["EMS", "EMS"], ["EMS Premium", "EMS Premium"], [rates[0].name, "FedEx"]]) {
      await rate(choice).check();
      assert.equal(await table.getByRole("radio", {checked: true}).count(), 1);
      const control = button("Сформировать квитанцию " + name);
      for (const hover of [false, true]) {
        if (hover) await control.hover();
        const ratios = await control.evaluate(el => {
          const luminance = color => {
            const [r, g, b] = color.match(/\d+/g).map(Number).map(value => value / 255)
              .map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
            return 0.2126 * r + 0.7152 * g + 0.0722 * b;
          };
          const bg = luminance(getComputedStyle(el).backgroundColor);
          return [".mantine-Button-label", "svg"].map(selector => {
            const fg = luminance(getComputedStyle(el.querySelector(selector)).color);
            return (bg + 0.05) / (fg + 0.05);
          });
        });
        assert.ok(ratios.every(ratio => ratio >= 4.5), name + " contrast " + ratios);
      }
    }
    await rate(rates[1].name).check();
    assert.equal(emsCalls.length, 0);
    assert.equal(fedexRequests.length, 0);
    // First issue, no documents or valuation. Even an unchanged revision must replace local edits.
    const sample = rows[25], readyStatus = sample.status;
    const field = name => page.getByLabel(name, {exact: true});
    const gross = field("Вес брутто, г"), packaging = field("Тип упаковки");
    const sides = ["Длина", "Ширина", "Высота"].map(side => field(side + ", см"));
    const warning = page.locator(".fedex-warning");
    const marks = page.locator(".shipment-form mark");
    const price = i => field("Цена позиции " + i + ", USD");
    const qty = i => field("Количество позиции " + i);
    const target = field("Customs value");
    const fitValue = button("Подогнать");
    const total = page.locator(".ems-lines tfoot td").last();
    for (const [choice, carrier] of [["EMS", "EMS"], ["EMS Premium", "EMS Premium"], [rates[1].name, "FedEx"]]) {
      const backend = carrier === "FedEx" ? "fedex" : "ems";
      const invoiceUrl = origin + "/api/" + backend + "/invoices/" + sample.id;
      const closed = "Накладная в 1С закрыта.";
      let unavailable = false, badSender = false;
      await page.route(invoiceUrl, route => {
        if (unavailable) return route.fulfill({ status: 504, json: { detail: "Нет ответа от 1С" } });
        const open = sample.status === readyStatus;
        return route.fulfill({ json: {
          ...sample, ...catalog, carrier, services, ...(backend === "fedex" ? fedexFields(badSender) : { sender: {} }),
          revision: "same", issues: [], blocked: open ? [] : [closed],
          item_kinds: ["MOBS"], product_ids: [{mpid: "PART-1_MOBS", nspid: "PART-1", spid: "NO"}],
          parcel: { recipient: { ...(backend === "fedex" ? fedexRecipient : recipient),
              city: open ? "Melbourne" : "Sydney" }, country: "AU",
            service: "31", tax_id: "", gross: 150, length: 22, width: 18, height: 9, items: [{...lines[0], origin:"DE"}] },
        } });
      });
      sample.status = "Доставлен";
      await gross.fill("1750");
      await sides[0].fill("42");
      await packaging.selectOption("FEDEX_BOX");
      assert.equal(await table.count(), 0);
      const [calculation] = await Promise.all([page.waitForRequest(req => req.url().endsWith("/delivery")), openService(choice, carrier)]);
      assert.deepEqual(calculation.postDataJSON(), {packaging_type:"FEDEX_BOX", gross:1750, length:42, width:14, height:12});
      assert.equal(await gross.inputValue(), "1750");
      assert.equal(await packaging.inputValue(), "FEDEX_BOX");
      assert.equal(await sides[0].inputValue(), "42");
      const issueName = "Оформить " + carrier + " с трек-номером";
      const issue = button(issueName);
      const refresh = page.locator(".shipment-panel .shipment-refresh:enabled");
      const city = page.getByLabel("Город", { exact: true });
      await text(closed).waitFor();
      await refresh.waitFor();
      assert.ok(await issue.isDisabled());
      await city.fill("Edited");
      assert.equal(await target.inputValue(), "10.00");
      await price(1).fill("2,01");
      await qty(1).fill("3");
      assert.equal(await total.innerText(), "6.03 USD");
      assert.equal(await target.inputValue(), "6.03");
      await target.fill("0.29");
      assert.ok(await fitValue.isDisabled());
      await target.fill("1,00");
      await fitValue.click();
      assert.equal(await price(1).inputValue(), "0.33");
      await page.getByText(/3 × 0.33 . 0.01 = 1.00 USD/).waitFor();
      assert.equal(await total.innerText(), "1.00 USD");
      await button("Добавить строку").click();
      const article = field("Артикул позиции 2");
      const extra = page.locator(".ems-lines tbody tr").nth(1);
      const aligned = row => row.evaluate(el => {
        const fields = el.querySelectorAll("td:not(:first-child) input, .shipment-part input");
        const tops = Array.from(fields, input => input.getBoundingClientRect().top);
        return tops.length === 7 && Math.max(...tops) - Math.min(...tops) <= 1;
      });
      assert.ok(await aligned(extra), "empty product fields should align");
      const requestsBefore = articleReads.length;
      await article.fill("part-");
      await page.waitForTimeout(330);
      assert.equal(articleReads.length, requestsBefore);
      assert.equal(await page.getByRole("option", {name:/PART-1/}).count(), 0);
      await article.fill("part-1");
      const match = page.getByText("PART-1 (MOBS)", {exact:true});
      await match.waitFor();
      assert.equal(articleReads.at(-1), "PART-1");
      assert.ok(await page.getByText("PART-1 (OEM)", {exact:true}).isVisible());
      await match.click();
      assert.equal(await article.inputValue(), "PART-1");
      assert.equal(await field("Название позиции 2").inputValue(), "Filter kit");
      assert.equal(await field("Нетто строки 2, г").inputValue(), "85");
      assert.equal(await field("Страна производства позиции 2").inputValue(), "DE");
      assert.equal(await extra.locator(".shipment-check-origin").count(), 0);
      assert.equal(await field("HS-код позиции 2").inputValue(), "001234");
      assert.equal(await price(2).inputValue(), "10.90");
      if (backend === "fedex") assert.equal(await field("Тип товара позиции 2").inputValue(), "MOBS");
      assert.ok(await aligned(extra), "fields should align after country and SKU");
      await qty(2).fill("2");
      assert.equal(await field("Нетто строки 2, г").inputValue(), "170");
      assert.equal(await total.innerText(), "22.80 USD");
      await field("Нетто строки 2, г").fill("95");
      await qty(2).fill("1");
      assert.equal(await field("Нетто строки 2, г").inputValue(), "95");
      await article.click();
      await page.getByText("PART-1 (OEM)", {exact:true}).click();
      assert.equal(await field("Название позиции 2").inputValue(), "Seal");
      assert.equal(await field("Страна производства позиции 2").inputValue(), "KR");
      await extra.getByText(/Проверьте страну производства/).waitFor();
      assert.equal(await price(2).inputValue(), "2.35");
      if (backend === "fedex") assert.equal(await field("Тип товара позиции 2").inputValue(), "OEM");
      for (const width of [1366, 1024, 390, 320]) {
        await page.setViewportSize({width, height: 850});
        assert.ok(await page.locator(".ems-scroll").evaluate(el => el.scrollWidth <= el.clientWidth + 1));
        if (process.env.PREVIEW_DIR) {
          await fs.mkdir(process.env.PREVIEW_DIR, {recursive: true});
          await page.locator(".ems-lines").screenshot({style: ".shipment-actions { visibility: hidden }", path: path.join(process.env.PREVIEW_DIR, "goods-" + backend + "-" + width + ".png")});
        }
      }
      await page.setViewportSize({width:1366, height:850});
      await field("Страна производства позиции 2").fill("jp");
      assert.equal(await field("Страна производства позиции 2").inputValue(), "JP");
      assert.equal(await extra.locator(".shipment-check-origin").count(), 0);
      await article.fill("0009");
      assert.equal(await field("Название позиции 2").inputValue(), "");
      assert.equal(await price(2).inputValue(), "");
      assert.equal(await field("HS-код позиции 2").inputValue(), "");
      assert.equal(await field("Нетто строки 2, г").inputValue(), "");
      if (backend === "fedex") await field("Тип товара позиции 2").fill("RNKR");
      await field("Название позиции 2").fill("New part");
      await field("Нетто строки 2, г").fill("15");
      await field("Страна производства позиции 2").fill("KR");
      await field("HS-код позиции 2").fill("012345");
      await price(2).fill("2.50");
      assert.equal(await total.innerText(), "3.50 USD");
      await button("Удалить строку 1").click();
      assert.equal(await field("Артикул позиции 1").inputValue(), "0009");
      assert.equal(await total.innerText(), "2.50 USD");
      await target.fill("1.11");
      sample.status = readyStatus;
      if (backend === "fedex") {
        badSender = true;
        await refresh.click();
        await warning.first().waitFor();
        await refresh.waitFor();
        assert.match((await warning.allInnerTexts()).join(" "), /отправител/i);
        assert.ok((await marks.allTextContents()).includes("Ж"));
        assert.ok(await issue.isDisabled());
        badSender = false;
      }
      await refresh.click();
      await page.getByRole("button", { name: issueName, exact: true, disabled: false }).waitFor();
      assert.equal(await warning.count(), 0);
      assert.equal(await marks.count(), 0);
      assert.equal(await page.locator(".shipment-bar strong").textContent(), backend === "ems" ? carrier : services[rates[1].service]);
      await text("Статус в 1С · " + readyStatus).waitFor();
      assert.equal(await text(closed).count(), 0);
      assert.equal(await city.inputValue(), "Melbourne");
      assert.equal(await gross.inputValue(), "150");
      assert.equal(await packaging.inputValue(), "YOUR_PACKAGING");
      assert.equal(await sides[0].inputValue(), "22");
      for (const invalid of ["-1", "3.5", "10000"]) {
        await sides[0].fill(invalid);
        assert.ok(await issue.isDisabled(), "length " + invalid);
      }
      await sides[0].fill("22");
      assert.equal(await target.inputValue(), "10.00");
      assert.equal(await price(1).inputValue(), "5.00");
      assert.equal(await qty(1).inputValue(), "2");
      assert.equal(await field("Название позиции 1").inputValue(), "Filter 1");
      await price(1).fill("0.09");
      assert.ok(await issue.isDisabled());
      await price(1).fill("0.10");
      assert.ok(await issue.isEnabled());
      await qty(1).fill("4");
      await target.fill("133.33");
      await fitValue.click();
      assert.equal(await price(1).inputValue(), "33.33");
      await page.getByText(/4 × 33.33 . 0.01 = 133.33 USD/).waitFor();
      assert.equal(await page.locator(".ems-lines tbody tr").count(), 1);
      assert.equal(await total.innerText(), "133.33 USD");
      await fitValue.click();
      assert.equal(await page.locator(".shipment-adjustment").count(), 1);
      await qty(1).fill("2");
      await target.fill("20.50");
      assert.ok(await issue.isDisabled());
      await fitValue.click();
      assert.ok(await issue.isEnabled());
      unavailable = true;
      await refresh.click();
      await page.locator(".shipment-panel").getByText(/Нет ответа от 1С/).waitFor();
      await refresh.waitFor();
      assert.ok(await issue.isDisabled());
      unavailable = false;
      const orderUrl = origin + "/api/onec-orders/" + sample.id;
      await page.route(orderUrl, route => route.fulfill({ status: 504, json: { detail: "Заказ недоступен" } }));
      await refresh.click();
      await page.locator(".shipment-panel").getByText(/Заказ недоступен/).waitFor();
      await refresh.waitFor();
      assert.ok(await issue.isDisabled());
      await page.unroute(orderUrl);
      sample.status = "Отправлен";
      await refresh.click();
      await text(closed).waitFor();
      await refresh.waitFor();
      assert.ok(await issue.isDisabled());
      await text("Статус в 1С · Отправлен").waitFor();
      await gross.fill("995");
      await button("К заказу").click();
      assert.equal(await gross.inputValue(), "995");
      await button("Вернуть данные 1С").click();
      assert.equal(await gross.inputValue(), "1500");
      await page.locator(".oc-summary").getByText(/Отправлен/).waitFor();
      await rowFor(25).locator(".oc-status").filter({hasText: "Отправлен"}).waitFor();
      await page.unroute(invoiceUrl);
      sample.status = readyStatus;
    }
    assert.equal(fedexRequests.length + submissions.length, 0);
    await openService(rates[1].name, "FedEx");
    const fedexRegister = button("Оформить FedEx с трек-номером");
    await fedexRegister.waitFor();
    assert.equal(await packaging.inputValue(), "FEDEX_PAK");
    await page.getByText(/Внутренние размеры FedEx · 30,48/).waitFor();
    await page.getByText(/В 1С указан перевозчик «EMS Premium». Вы оформляете FedEx/).waitFor();
    await page.getByText(/Посылка легче на 30 г/).waitFor();
    assert.ok(await fedexRegister.isDisabled());
    await checkShipmentLayout("FedEx");
    const streets = [1, 2, 3].map(n => field("Адрес " + n));
    const counters = page.locator(".shipment-address .fedex-count");
    assert.deepEqual(await Promise.all(streets.map(line => line.inputValue())), ["Example Street", "Unit 3", "Gate B"]);
    assert.deepEqual(await counters.allInnerTexts(), ["14 / 35", "6 / 35", "6 / 35"]);
    await streets[1].fill("");
    assert.equal(await counters.nth(1).innerText(), "0 / 35");
    await streets[1].fill("Unit 4");
    const fit = button("Подогнать под общий вес");
    const restore = button("Вернуть исходные веса");
    const firstWeight = page.getByLabel("Нетто строки 1, г", {exact: true});
    await page.getByText("KRV26120300001234", {exact: true}).waitFor();
    await page.getByText(/M-PID PART-1_MOBS/).waitFor();
    await page.getByText(/NS-PID PART-1 · S-PID NO/).waitFor();
    for (const [i, duties, mode] of [[0,"DDP","ETD"], [1,"DAP","MANUAL"]]) {
      if (i) {
        await button("К заказу").click();
        await receipts.getByText("100000000001").waitFor();
        await receipts.getByText("Тариф не сохранён").waitFor();
        assert.equal(await toggleReceipts.count(), 0);
        await checkFiles(0, ["/api/fedex/documents/fed-1/label.pdf", "/api/fedex/documents/fed-1/invoice.pdf"]);
        await openService(rates[0].name, "FedEx");
      }
      await page.getByLabel("HS-код позиции 1", {exact:true}).fill("012345");
      const control = i ? button("Перевыпустить квитанцию FedEx") : fedexRegister;
      assert.ok(await control.isDisabled());
      if (i) await checkHistory("FedEx");
      await page.getByRole("radio", {name: i ? /Суммы уже в USD/ : /Пересчитать из RUB/}).check();
      await text("В документах будет «GASKET AND CAP AND SEAL»").waitFor();
      const description = page.getByLabel("Название позиции 1", {exact:true});
      assert.equal(await description.inputValue(), "GASKET & CAP & SEAL");
      await description.fill("A".repeat(66) + "&B");
      assert.ok(await control.isDisabled());
      await description.fill("&&");
      assert.ok(await control.isDisabled());
      await description.fill("GASKET & CAP & SEAL");
      assert.ok(await control.isEnabled());
      // Check each address line independently on both first issue and reissue.
      for (const [index, street] of streets.entries()) {
        const counter = counters.nth(index);
        const original = await street.inputValue();
        await street.fill("A".repeat(35));
        assert.equal(await counter.innerText(), "35 / 35");
        assert.notEqual(await counter.getAttribute("data-overflow"), "true");
        assert.ok(await control.isEnabled());
        await street.fill("A".repeat(36));
        assert.equal(await counter.innerText(), "36 / 35");
        assert.equal(await counter.getAttribute("data-overflow"), "true");
        const [red, green, blue] = await counter.evaluate(el => getComputedStyle(el).color.match(/\d+/g).map(Number));
        assert.ok(red > 2 * green && red > 2 * blue);
        if (!i && index === 1 && process.env.PREVIEW_DIR) {
          await streets[0].evaluate(el => el.scrollIntoView({block: "center"}));
          await page.screenshot({path: path.join(process.env.PREVIEW_DIR, "fedex-length.png")});
        }
        assert.ok(await control.isDisabled());
        assert.match((await warning.allInnerTexts()).join(" "), /35/);
        await street.fill(original);
        assert.equal(await warning.count(), 0);
        assert.ok(await control.isEnabled());
      }
      for (const [input, invalid] of [[streets[1], "|"], [field("Город"), "Я"], [field("Email"), "Ж"]]) {
        const original = await input.inputValue();
        await input.fill(original + invalid);
        assert.ok(await control.isDisabled());
        assert.ok(await warning.first().isVisible());
        assert.ok((await marks.allTextContents()).includes(invalid));
        if (invalid === "Я") {
          await page.locator(".fedex-reason").click();
          assert.ok(await input.evaluate(el => el === document.activeElement));
          if (!i && process.env.PREVIEW_DIR) {
            await page.screenshot({path: path.join(process.env.PREVIEW_DIR, "fedex-chars.png")});
          }
        }
        await input.fill(original);
        assert.equal(await marks.count(), 0);
        assert.equal(await warning.count(), 0);
        assert.ok(await control.isEnabled());
      }
      assert.equal(fedexRequests.length, i);
      for (const side of sides) assert.equal(await side.inputValue(), i ? "10" : "");
      if (!i) {
        await packaging.selectOption("YOUR_PACKAGING");
        assert.ok(await control.isDisabled(), "custom package requires dimensions");
        await packaging.selectOption("FEDEX_BOX");
        assert.ok(await control.isEnabled(), "branded parcel can omit all dimensions");
        await sides[0].fill("33");
        assert.ok(await control.isDisabled(), "partial dimensions");
        await sides[1].fill("24");
        await sides[2].fill("11");
      }
      for (const invalid of ["", "-1", "3.5", "10000000"]) {
        await gross.fill(invalid);
        assert.ok(await control.isDisabled(), "gross " + invalid);
      }
      await gross.fill("120");
      await firstWeight.fill("");
      assert.ok(await control.isDisabled());
      await button("Заполните строку 1").click();
      assert.ok(await firstWeight.evaluate(el => el === document.activeElement));
      await firstWeight.fill("111");
      await fit.click();
      assert.equal(await firstWeight.inputValue(), "120");
      assert.ok(await fit.isDisabled());
      if (!i) await firstWeight.fill("115");
      assert.ok(await control.isEnabled());
      assert.equal(await total.innerText(), i ? "20.00 USD" : "0.20 USD");
      if (i) {
        await button("Удалить строку 1").click();
        assert.ok(await control.isDisabled());
        await button("Добавить строку").click();
        await field("Артикул позиции 1").fill("0009");
        await description.fill("Replacement & Seal");
        await qty(1).fill("4");
        await price(1).fill("5.00");
        await firstWeight.fill("120");
        await field("Страна производства позиции 1").fill("KR");
        await field("HS-код позиции 1").fill("012345");
        assert.ok(await control.isDisabled());
        await field("Тип товара позиции 1").fill("rnkr");
        await page.getByText(/M-PID 0009_RNKR/).waitFor();
        assert.ok(await control.isEnabled());
      }
      await gross.fill(i ? "122" : "165");
      await (i ? button("Перевыпустить квитанцию FedEx") : fedexRegister).click();
      await page.getByRole("dialog").getByText(i ? /122 г · 10 × 10 × 10 см/ : /FedEx Box · 165 г · 33 × 24 × 11 см/).waitFor();
      const request = button("Получить трек FedEx");
      await page.getByRole("dialog", { name: /квитанции FedEx/ }).getByText(/Вы оформляете FedEx/).waitFor();
      await checkConfirmation("FedEx");
      assert.ok(await request.isDisabled());
      assert.equal(await page.getByLabel("Услуга FedEx").count(), 0);
      assert.ok(await page.getByRole("radio", {name: /^DAP/}).isChecked());
      const purpose = page.getByLabel("Цель отправления");
      assert.equal(await purpose.inputValue(), "SAMPLE");
      assert.equal(await purpose.locator("option").count(), 6);
      if (!i) await purpose.selectOption({label: "SOLD — Продажа"});
      if (duties === "DDP") await page.getByRole("radio", {name: /^DDP/}).check();
      const etd = page.getByRole("radio", {name: /^ETD/});
      const manual = page.getByRole("radio", {name: /^Manual Invoice/});
      if (i) {
        assert.ok(await etd.isDisabled());
        assert.ok(await manual.isChecked());
        await page.getByRole("dialog", { name: /квитанции FedEx/ })
          .getByText(/Фирменный бланк обязателен. Нужна подпись/).waitFor();
      } else {
        assert.ok(!await manual.isChecked() && !await etd.isChecked());
        await etd.check();
      }
      assert.ok(await request.isDisabled());
      const delivery = page.getByRole("checkbox", { name: "Включать доставку в инвойс" });
      assert.ok(!await delivery.isChecked());
      await delivery.check();
      await page.getByRole("dialog").getByText("Shipping", {exact: true}).waitFor();
      await page.getByRole("dialog").getByText(i ? "5.00 USD" : "0.05 USD", {exact: true}).waitFor();
      assert.equal(await page.getByRole("dialog").getByText(i ? "25.00 USD" : "0.25 USD", {exact: true}).count(), 2);
      await page.getByRole("dialog").getByRole("checkbox", {name: /Подтверждаю/}).check();
      assert.equal(fedexRequests.length, i);
      await request.click();
      await page.locator('a[href="/api/fedex/documents/fed-' + (i+1) + '/label.pdf"]').waitFor();
      await page.locator('a[href="/api/fedex/documents/fed-' + (i+1) + '/invoice.pdf"]').waitFor();
      const expected = i ? "Проверить в FedEx" : "Доставлено";
      assert.equal((await page.locator(".ems-doc .delivery-badge").first().innerText()).trim(), expected);
      assert.equal((await page.locator(".shipment-summary .delivery-badge").innerText()).trim(), expected);
      const sent = fedexRequests[i];
      assert.equal(sent.parcel.recipient.street, "Example Street\nUnit " + (i ? "3" : "4") + "\nGate B");
      assert.equal(sent.service, i ? "FEDEX_INTERNATIONAL_PRIORITY" : "INTERNATIONAL_ECONOMY");
      assert.equal(sent.parcel.length, i ? 10 : 33);
      assert.equal(sent.packaging_type, i ? "YOUR_PACKAGING" : "FEDEX_BOX");
      assert.equal(sent.parcel.packaging_type, undefined);
      assert.equal(sent.parcel.gross, i ? 122 : 165);
      assert.equal(sent.parcel.items[0].grams, i ? 120 : 115);
      assert.equal(sent.amount_mode, i ? "already_usd" : "convert");
      assert.equal(sent.parcel.items[0].cents, i ? 2000 : 20);
      assert.deepEqual(sent.customs, {total_cents: i ? 2000 : 20,
        rows: [i ? {source_index: null, kind: "RNKR"} : {source_index: 0}]});
      assert.equal(sent.parcel.items[0].part, i ? "0009" : "PART-1");
      assert.equal(sent.parcel.items[0].qty, i ? 4 : 2);
      assert.deepEqual(Object.keys(sent.parcel.items[0]).sort(), Object.keys(lines[0]).sort());
      assert.equal(sent.invoice, mode);
      assert.equal(sent.shipment_purpose, i ? "SAMPLE" : "SOLD");
      assert.equal(sent.include_shipping, true);
      assert.ok(!("shipping_cents" in sent));
      assert.equal(sent.duties, duties);
      assert.equal(sent.confirm_reissue, !!i);
      assert.equal(sent.parcel.items[0].hs, "012345");
      assert.equal(sent.parcel.items[0].description, i ? "Replacement AND Seal" : "GASKET AND CAP AND SEAL");
      assert.equal(sent.reissue_of, i ? "fed-1" : undefined);
      await button("Перевыпустить квитанцию FedEx").waitFor();
    }
    await text("Отменено").waitFor();
    await text("Отменённая квитанция PDF").waitFor();
    assert.equal(lookups.length, 0);
    await button("К заказу").click();
    await receipts.getByText("100000000002").waitFor();
    await receipts.getByText("$41.20").waitFor();
    assert.match(await receipts.locator(".delivery-badge").innerText(), /Статус недоступен/);
    await downloadFile(0, "/api/fedex/documents/fed-2/label.pdf");
    assert.deepEqual(await tracks(), ["100000000002"]);
    assert.equal(await toggleReceipts.getAttribute("aria-expanded"), "false");
    await toggleReceipts.click();
    assert.deepEqual(await tracks(), ["100000000002", "100000000001"]);
    await receipts.last().getByRole("button", {name: /Customs value · 0.20 USD/}).click();
    const declared = page.getByRole("table", { name: "Товары, переданные перевозчику" });
    await declared.getByText("GASKET AND CAP AND SEAL").waitFor();
    assert.equal(await declared.locator("tbody tr").count(), 1);
    await button("Закрыть товары").click();
    assert.match(await receipts.last().innerText(), /отмен/i);
    await checkFiles(1, ["/api/fedex/documents/fed-1/label.pdf", "/api/fedex/documents/fed-1/invoice.pdf"]);
    await checkNoSyncRows();
    await button("Документы FedEx").click();
    await text("Отменённая квитанция PDF").waitFor();
    assert.equal(await button("Перевыпустить квитанцию FedEx").count(), 0);
    await button("К заказу").click();
    await openService("EMS");
    await page.getByText(/AWB EMS содержит первые 4 позиции/).waitFor();
    assert.equal(await page.locator(".ems-lines tbody tr").count(), 15);
    assert.equal(await page.getByLabel("HS-код позиции 15").inputValue(), "842123");
    assert.equal(await page.locator(".ems-search").count(), 0);
    assert.ok(emsCalls.includes("/api/ems/invoices/" + rows[25].id));
    assert.ok(emsCalls.filter(x => x.includes("/documents")).every(x => x.endsWith("?invoice_id=" + rows[25].id)));
    await text("Рабочий режим").waitFor();
    await page.getByText(/В 1С указан перевозчик «FedEx». Вы оформляете EMS/).waitFor();
    assert.equal(await text("Оформление недоступно").count(), 0);
    assert.equal(await button("Предпросмотр PDF").count(), 0);
    const register = button("Оформить EMS с трек-номером");
    const code = page.getByLabel("HS-код позиции 5", {exact: true});
    assert.equal(await code.inputValue(), "");
    assert.ok(await register.isDisabled());
    await checkShipmentLayout("EMS");
    await page.getByLabel("Страна производства позиции 5").fill("de");
    const netWeight = page.getByLabel("Нетто строки 5, г");
    const mismatch = text("Вес посылки отличается от веса товаров");
    assert.equal(await mismatch.count(), 0);
    await fit.click();
    assert.equal(await netWeight.inputValue(), "375");
    assert.equal(await firstWeight.inputValue(), "150");
    await restore.click();
    assert.equal(await netWeight.inputValue(), "");
    await netWeight.fill("75");
    await page.getByText(/Посылка тяжелее на 300 г/).waitFor();
    await code.fill("123");
    assert.ok(await register.isDisabled());
    await code.fill("012345");
    await page.getByLabel("Название позиции 5", {exact:true}).fill('Filter & "Seal"; [L] – 2×3');
    assert.ok(await register.isDisabled());
    await page.getByRole("radio", {name: /Суммы уже в USD/}).check();
    assert.ok(await register.isEnabled());
    await fit.click();
    assert.equal(await mismatch.count(), 0);
    assert.equal(await page.locator(".ems-lines tfoot td").nth(2).innerText(), "1500");
    await restore.click();
    assert.equal(await firstWeight.inputValue(), "150");
    assert.equal(await netWeight.inputValue(), "");
    assert.equal(await code.inputValue(), "012345");
    await netWeight.fill("375");
    assert.equal(await mismatch.count(), 0);
    await netWeight.fill("376");
    await page.getByText(/Посылка легче на 1 г/).waitFor();
    assert.ok(await register.isEnabled());
    await netWeight.fill("");
    assert.ok(await register.isDisabled());
    await netWeight.fill("75");
    const region = page.getByLabel("Регион (Province code)", {exact:true});
    const zip = page.getByLabel("Индекс", {exact:true});
    const country = page.getByLabel("Код страны", {exact:true});
    const destination = page.getByLabel("Страна получателя", {exact:true});
    assert.equal(await destination.inputValue(), "Австралия");
    await text("GeoNames").waitFor();
    assert.equal(await region.inputValue(), "NSW");
    await zip.fill("2620");
    assert.equal(await region.inputValue(), "");
    await page.getByText(/Не удалось однозначно определить регион/).waitFor();
    await zip.fill("2000");
    await text("GeoNames").waitFor();
    await country.fill("NZ");
    assert.equal(await destination.inputValue(), "Новая Зеландия");
    assert.equal(await region.inputValue(), "");
    await page.getByText(/Не удалось однозначно определить регион/).waitFor();
    await country.fill("AU");
    await region.fill("Manual");
    await page.waitForTimeout(500);
    assert.equal(await region.inputValue(), "Manual");
    await region.fill("NSW");
    await gross.fill("1600");
    await packaging.selectOption("FEDEX_BOX");
    for (const side of sides) await side.fill("");
    assert.ok(await register.isDisabled(), "EMS needs all dimensions even for a branded package");
    for (const [i, side] of sides.entries()) await side.fill(["35", "20", "11"][i]);
    await register.click();
    const dialog = page.getByRole("dialog", { name: /квитанции EMS/ });
    const radio = name => dialog.getByRole("radio", {name, exact:true});
    const exportFlag = dialog.getByRole("checkbox", { name: /수출면장건/ });
    await dialog.getByText(/요금후납/).waitFor();
    await checkConfirmation("EMS");
    await dialog.getByText(/HS-коды по порядку строк .*012345/).waitFor();
    await dialog.getByText("Реальная заявка на забор посылки").waitFor();
    await dialog.getByText(/FedEx Box · 1600 г · 35 × 20 × 11 см/).waitFor();
    await dialog.getByText(/1С не подтвердила приём параметров посылки/).waitFor();
    assert.ok(await radio("Sample 상품견본").isChecked());
    assert.equal(await radio("EMS").count(), 0);
    assert.equal(await radio("EMS Premium").count(), 0);
    const printer = "Label Printer · 4 × 6″";
    const smallLabel = "EMS Small Label";
    const checkFormats = async (scope, selected = smallLabel) => {
      assert.ok(await scope.getByRole("radio", {name: selected, exact: true}).isChecked());
      const formats = scope.getByRole("radio", {name: /^(EMS Small Label|A4|Label Printer)/});
      assert.deepEqual(await formats.evaluateAll(inputs => inputs.map(input => input.value)),
        ["small_label", "a4", "label_printer"]);
    };
    await checkFormats(dialog);
    await dialog.getByText(/Длинный бланк с перфорацией/).waitFor();
    await radio("A4").check();
    assert.equal(await exportFlag.isChecked(), false);
    await dialog.getByText(/Вы оформляете EMS\./).waitFor();
    assert.ok(await button("Зарегистрировать в Korea Post").isEnabled());
    await dialog.getByText("Отмена").click();
    assert.equal(submissions.length, 0);
    await register.click();
    await checkFormats(dialog);
    await radio(printer).check();
    const shipping = dialog.getByRole("checkbox", {name: "Включать доставку в инвойс"});
    assert.ok(!await shipping.isChecked());
    await shipping.check();
    await dialog.getByText("5.01 USD", {exact: true}).waitFor();
    assert.equal(await dialog.getByText("155.01 USD", {exact: true}).count(), 2);
    await radio("Merchandise 상품").check();
    await exportFlag.check();
    const submit = dialog.getByText("Зарегистрировать в Korea Post", { exact: true });
    assert.ok(await submit.isDisabled());
    await dialog.getByRole("textbox").fill("AAA00000000001");
    assert.equal(submissions.length, 0);
    await submit.click();
    await text("Заявка Korea Post").waitFor();
    const labels = page.locator(".ems-panel");
    const pdfLink = name => labels.getByRole("link", {name, exact: true});
    const labelUrl = "/api/ems/documents/first/pdf?label_only=true";
    const smallLabelUrl = labelUrl + "&label_format=small_label";
    const invoiceUrlEms = "/api/ems/documents/first/invoice.pdf";
    const freeTitle = "AWB EMS без доставки";
    const paidTitle = "AWB EMS с доставкой";
    await checkFormats(labels, printer);
    assert.equal(await pdfLink(freeTitle).count(), 0);
    assert.equal(await pdfLink(paidTitle).getAttribute("href"),
      labelUrl + "&label_format=label_printer");
    assert.equal(await pdfLink("Инвойс").getAttribute("href"), invoiceUrlEms);
    await labels.getByRole("radio", {name: smallLabel, exact:true}).check();
    assert.equal(await pdfLink(paidTitle).getAttribute("href"), smallLabelUrl);
    assert.equal(await pdfLink("Инвойс").getAttribute("href"), invoiceUrlEms);
    await labels.getByRole("radio", {name: "A4", exact: true}).check();
    assert.equal(await pdfLink(paidTitle).getAttribute("href"), labelUrl);
    assert.equal(submissions.length, 1);
    assert.ok(!("label_format" in submissions[0].parcel));
    assert.equal(await button("Перегенерировать").count(), 0);
    assert.equal(submissions[0].mode, "production");
    assert.equal(submissions[0].packaging_type, "FEDEX_BOX");
    assert.equal(submissions[0].parcel.gross, 1600);
    assert.deepEqual(["length", "width", "height"].map(key => submissions[0].parcel[key]), [35, 20, 11]);
    assert.equal(submissions[0].include_shipping, true);
    assert.equal(submissions[0].amount_mode, "already_usd");
    const replace = page.getByRole("button", {name: /^Перевыпустить квитанцию EMS( Premium)?$/});
    assert.ok(await replace.isDisabled());
    assert.ok(submissions[0].confirm);
    assert.equal(submissions[0].parcel.category, "Merchandise");
    assert.equal(submissions[0].parcel.export_number, "AAA00000000001");
    assert.equal(submissions[0].parcel.service, "31");
    assert.equal(submissions[0].parcel.items[4].description, "Filter AND Seal, (L) - 2 X 3");
    assert.equal(submissions[0].parcel.items[4].part, "PART-5");
    await checkTracking(25, "EG000000001KR", "В пути", "Квитанция 40 000 ₩ $30.00");
    await button("Повторить запись трека в 1С").click();
    await text("Трек в 1С").waitFor();
    assert.equal(emsCalls.filter(p=>p.endsWith("/documents")).length, 1);
    await button("К заказу").click();
    await openService("EMS Premium");
    await page.getByText(/В 1С указан перевозчик «FedEx». Вы оформляете EMS Premium/).waitFor();
    await checkHistory("EMS", async () => {
      await checkFormats(labels);
      assert.equal(await pdfLink(paidTitle).getAttribute("href"), smallLabelUrl);
    });
    await button("Перевыпустить квитанцию EMS Premium").waitFor();
    await gross.fill("1800");
    await sides[1].fill("15");
    await qty(1).fill("3");
    await price(1).fill("13.00");
    await target.fill("71,39");
    await fitValue.click();
    assert.equal(await total.innerText(), "71.39 USD");
    assert.equal(await price(1).inputValue(), "5.18");
    await page.getByText(/Поправка −0.01 USD/).waitFor();
    await replace.click();
    await dialog.getByText("Перевыпустить квитанцию с новым треком?").waitFor();
    await checkFormats(dialog);
    await radio("A4").check();
    assert.equal(await dialog.locator(".delivery-badge").innerText(), "В пути");
    await dialog.getByText(/Вы оформляете EMS Premium/).waitFor();
    assert.equal(await radio("EMS").count(), 0);
    assert.equal(await radio("EMS Premium").count(), 0);
    assert.equal(await dialog.getByLabel("Номер экспортной декларации").count(), 0);
    const issueAgain = button("Получить новый трек");
    const accept = dialog.getByRole("checkbox", { name: /Подтверждаю новую заявку/ });
    assert.ok(await issueAgain.isDisabled());
    await accept.check();
    await dialog.getByText("Отмена").click();
    assert.equal(submissions.length, 2); // initial application and sync
    await replace.click();
    await checkFormats(dialog);
    assert.ok(await issueAgain.isDisabled());
    await accept.check();
    assert.ok(!await shipping.isChecked());
    await shipping.check();
    await dialog.getByText("Расхождение 0.01 USD").waitFor();
    assert.ok(await issueAgain.isDisabled());
    await shipping.uncheck();
    await issueAgain.click();
    await text("Предыдущая · без отмены").waitFor();
    assert.equal(submissions.length, 3);
    assert.equal(submissions[2].include_shipping, false);
    assert.equal(submissions[2].parcel.service, "32");
    assert.equal(submissions[2].parcel.gross, 1800);
    assert.equal(submissions[2].parcel.width, 15);
    assert.equal(submissions[2].packaging_type, "YOUR_PACKAGING");
    assert.equal(submissions[2].customs.total_cents, 7139);
    assert.ok(submissions[2].customs.rows.every(row => row.fitted === true));
    assert.equal(submissions[2].parcel.items.reduce((sum, row) => sum + row.cents, 0), 7139);
    assert.equal(submissions[2].parcel.items[0].qty, 3);
    assert.equal(submissions[2].parcel.export_number, "");
    assert.ok(submissions[2].confirm_reissue && submissions[2].reissue_of === "first");
    const newLabel = "/api/ems/documents/second/pdf?label_only=true";
    const newSmallLabel = newLabel + "&label_format=small_label";
    const newInvoice = "/api/ems/documents/second/invoice.pdf";
    await checkFormats(labels);
    assert.equal(await pdfLink(paidTitle).count(), 2);
    assert.equal(await pdfLink(freeTitle).count(), 1);
    assert.equal(await pdfLink(freeTitle).getAttribute("href"), newSmallLabel + "&hide_postage=true");
    assert.equal(await pdfLink(paidTitle).first().getAttribute("href"), newSmallLabel + "&hide_postage=false");
    assert.equal(await pdfLink(paidTitle).last().getAttribute("href"), smallLabelUrl);
    assert.equal(await pdfLink("Инвойс").count(), 2);
    assert.equal(await pdfLink("Инвойс").first().getAttribute("href"), newInvoice);
    await labels.getByRole("radio", {name: printer}).check();
    assert.equal(await pdfLink(freeTitle).getAttribute("href"), newLabel + "&label_format=label_printer&hide_postage=true");
    assert.equal(await pdfLink(paidTitle).first().getAttribute("href"), newLabel + "&label_format=label_printer&hide_postage=false");
    assert.equal(await pdfLink(paidTitle).last().getAttribute("href"),
      labelUrl + "&label_format=label_printer");
    await labels.getByRole("radio", {name: "A4", exact: true}).check();
    assert.equal(await pdfLink(freeTitle).getAttribute("href"), newLabel + "&hide_postage=true");
    assert.equal(await pdfLink(paidTitle).first().getAttribute("href"), newLabel + "&hide_postage=false");
    assert.equal(await pdfLink(paidTitle).last().getAttribute("href"), labelUrl);
    assert.equal(await pdfLink("Инвойс").first().getAttribute("href"), newInvoice);
    assert.equal(submissions.length, 3);
    assert.equal(await text("Трек в 1С").count(), 1);
    const history = page.locator(".ems-doc");
    assert.deepEqual(await history.first().locator(".delivery-badge").allTextContents(), ["Ждём статус", "В пути"]);
    assert.match(await history.first().innerText(), /EG000000002KR.*\$37.50.*50\s000 ₩/);
    assert.match(await history.last().innerText(), /EG000000001KR.*\$30.00.*40\s000 ₩/);
    await button("К заказу").click();
    await receipts.getByText("EG000000002KR").waitFor();
    await receipts.first().getByRole("button", {name: /Customs value · 71.39 USD/}).click();
    await declared.getByText("PART-15", { exact: true }).waitFor();
    await declared.getByText("Поправка −0.01 USD", { exact: true }).waitFor();
    assert.equal(await declared.locator("tbody tr").count(), 15);
    const viewport = page.viewportSize();
    for (const width of [viewport.width, 390, 320]) {
      await page.setViewportSize({width, height: viewport.height});
      assert.ok(await page.locator(".oc-declared-scroll").evaluate(el => el.scrollWidth <= el.clientWidth + 1));
      if (process.env.PREVIEW_DIR) {
        await page.screenshot({path: path.join(process.env.PREVIEW_DIR, "customs-history-" + width + ".png")});
      }
    }
    await page.setViewportSize(viewport);
    await button("Закрыть товары").click();
    assert.deepEqual(await tracks(), ["EG000000002KR"]);
    await receipts.first().getByText("Своя упаковка · 2375 г · 40 × 25 × 16 см").waitFor();
    assert.match(await receipts.first().innerText(), /\$37\.50[\s\S]*50\s000 ₩/);
    assert.equal(await receipts.locator(".delivery-badge").innerText(), "Ждём статус");
    assert.deepEqual(await receipts.first().locator(".oc-receipt-files a").allInnerTexts(),
      [freeTitle, paidTitle, "Инвойс"]);
    await checkFiles(0, [newSmallLabel + "&hide_postage=true", newSmallLabel + "&hide_postage=false", newInvoice]);
    await downloadFile(0, newSmallLabel + "&hide_postage=true");
    await downloadFile(0, newInvoice);
    await checkNoSyncRows();
    assert.equal(await toggleReceipts.getAttribute("aria-expanded"), "false");
    await toggleReceipts.press("Enter");
    assert.equal(await toggleReceipts.getAttribute("aria-expanded"), "true");
    assert.deepEqual(await tracks(), ["EG000000002KR", "EG000000001KR", "100000000002", "100000000001"]);
    assert.match(await receipts.nth(1).innerText(), /\$30\.00[\s\S]*40\s000 ₩/);
    assert.deepEqual(await receipts.nth(1).locator(".oc-receipt-files a").allInnerTexts(), [paidTitle, "Инвойс"]);
    await checkFiles(1, [smallLabelUrl, invoiceUrlEms]);
    await checkFiles(2, ["/api/fedex/documents/fed-2/label.pdf", "/api/fedex/documents/fed-2/invoice.pdf"]);
    if (process.env.PREVIEW_DIR) {
      await page.locator(".oc-receipts").screenshot({path: path.join(process.env.PREVIEW_DIR, "receipts.png")});
    }
    await checkNoSyncRows();
    const fedexLink = page.locator(".oc-detail").getByRole("link", { name: /Проверить в FedEx/ });
    assert.equal(await fedexLink.getAttribute("href"), "https://www.fedex.com/fedextrack/?trknbr=100000000002");
    assert.equal(await fedexLink.getAttribute("target"), "_blank");
    assert.match(await fedexLink.getAttribute("rel"), /noreferrer/);
    await toggleReceipts.click();
    assert.deepEqual(await tracks(), ["EG000000002KR"]);
    assert.equal(await page.locator(".oc-summary").getByRole("button", {name: /EMS|FedEx/}).count(), 0);
    await button("Закрыть заказ").click();
    await text("26–50 из 60").waitFor();
    await checkTracking(25, "EG000000002KR", "Ждём статус", "Квитанция 50 000 ₩ $37.50");
    await checkTracking(28, "100000000028", "Статус недоступен", "Тариф не сохранён");
    await checkTracking(29, "100000000029", "В пути", "Квитанция 54 933 ₩ $41.20");
    const listedFee = async i => (await rowFor(i).locator(".oc-receipt-fee").innerText()).replace(/\s+/g, " ");
    assert.equal(await listedFee(30), "Квитанция 78 000 ₩ Нет курса USD");
    assert.equal(await listedFee(31), "Квитанция $60.00 Нет курса KRW");
    assert.equal(await listedFee(32), "Квитанция 65 EUR");
    assert.equal(await page.locator(".oc-register .oc-track a").count(), 0);
    assert.match(await rowFor(29).locator(".delivery-badge").getAttribute("title"), /Не удалось обновить статус/);
    await text("Test buyer 28").click();
    await receipts.getByText("100000000028").waitFor();
    assert.deepEqual(await tracks(), ["100000000028"], "the older 1C track must not replace the current receipt");
    await checkFiles(0, ["/api/fedex/documents/fedex-sample/label.pdf"]);
    await checkNoSyncRows();
    await button("Закрыть заказ").click();
    // Both the existing receipt and a first issue with a legacy track require consent.
    const external = "000000000123";
    rows[25].tracking = external;
    await page.locator(".oc-register .oc-track").filter({hasText:"EG000000002KR"}).click();
    await receipts.getByText("EG000000002KR").waitFor();
    assert.deepEqual(await tracks(), ["EG000000002KR"]);
    assert.ok(!(await page.locator(".oc-detail").innerText()).includes(external));
    await button("Документы EMS").click();
    await pdfLink("Инвойс").first().waitFor();
    await checkFormats(labels);
    assert.equal(await pdfLink(freeTitle).getAttribute("href"), newSmallLabel + "&hide_postage=true");
    assert.equal(await pdfLink(paidTitle).first().getAttribute("href"), newSmallLabel + "&hide_postage=false");
    assert.equal(await replace.count(), 0);
    await button("К заказу").click();
    await openService("EMS");
    await page.getByText(/В ERP другой основной трек/).waitFor();
    await replace.click();
    await dialog.getByText(external, {exact:true}).waitFor();
    assert.ok(await issueAgain.isDisabled());
    await accept.check();
    await dialog.getByText("Отмена").click();
    await button("К заказу").click();
    assert.equal(submissions.length, 3);
    documents.length = 0;
    await openService("EMS");
    await page.getByText(/В ERP ещё нет квитанции EMS/).waitFor();
    simulateRejection = true;
    await register.click();
    await accept.check();
    await issueAgain.click();
    await text("Был отказ EMS").waitFor();
    const marked = page.locator(".ems-lines tr.ems-hs-rejected");
    assert.equal(await marked.count(), 1);
    assert.match(await marked.innerText(), /PART-5/);
    const choices = page.locator(".ems-hs-menu:visible [role=option]");
    await choices.first().waitFor();
    assert.equal(await code.evaluate(input => input === document.activeElement), true);
    assert.equal(await choices.count(), 2);
    assert.match(await choices.first().innerText(), /0123456789/);
    await code.press("Escape");
    await button("К заказу").click();
    const orderRow = page.locator(".oc-items tr.ems-hs-rejected");
    await orderRow.getByRole("button", {name:/EMS отклонила 012345/}).click();
    await choices.first().waitFor();
    assert.equal(await code.evaluate(input => input === document.activeElement), true);
    await page.getByText(/В ответах ERR-223 указаны HS-коды 012345/).waitFor();
    await code.fill("999900");
    await page.getByText(/Справочник недоступен/).waitFor();
    assert.equal(await code.inputValue(), "999900");
    await code.fill("012345");
    await choices.first().click();
    assert.equal(await code.inputValue(), "0123456789");
    assert.equal(await marked.count(), 0);
    assert.ok(lookups.every(path => /^\/api\/ems\/hs-codes\/[0-9]{4}$/.test(path)));
    assert.equal(await text("Был отказ EMS").count(), 0);
    await register.click();
    await dialog.getByText(/HS-коды по порядку строк .*0123456789/).waitFor();
    await dialog.getByText("Отмена").click();
    await code.fill("012345");
    await register.click();
    await dialog.getByText(external, {exact:true}).waitFor();
    assert.ok(await issueAgain.isDisabled());
    await accept.check();
    await issueAgain.click();
    await history.getByText(external, {exact:true}).waitFor();
    assert.equal(submissions.length, 4);
    assert.equal(submissions[3].confirm_mismatch, true);
    assert.equal(submissions[3].reissue_of, undefined);
    assert.equal(submissions[3].previous_tracking, undefined);
    await button("К заказу").click();
    await button("Закрыть заказ").click();
    const sortButton = label => button("Сортировать по полю «" + label + "»");
    const choose = async (label, option) => {
      await page.getByRole("textbox", { name: label, exact: true }).click();
      await page.getByRole("option", {name: option, exact: true}).click();
    };
    await sortButton("Итого").click();
    await text("1–25 из 60").waitFor();
    assert.equal(await page.locator(".oc-register tbody tr:first-child td:nth-child(3) b").innerText(), "Test buyer 59");
    await page.locator(".oc-pager").getByText("2", { exact: true }).click();
    await text("26–50 из 60").waitFor();
    const listScroll = page.locator(".oc-scroll");
    await listScroll.evaluate(el => { el.scrollTop = 320; });
    await page.reload();
    await text("26–50 из 60").waitFor();
    assert.equal(await listScroll.evaluate(el => el.scrollTop), 320);
    assert.equal(lastParams.get("sort"), "amount");
    assert.equal(lastParams.get("direction"), "desc");
    await sortButton("Итого").click();
    await text("1–25 из 60").waitFor();
    assert.equal(lastParams.get("direction"), "asc");
    assert.equal(await page.locator(".oc-register tbody tr:first-child td:nth-child(3) b").innerText(), "Test buyer 0");
    for (const [label, key] of Object.entries({
      "Номер заказа":"order", "Номер 1С":"number", "Клиент":"client", "Код клиента":"client_code",
      "Канал продаж":"project", "Страна":"country", "Статус":"status", "Дата":"date"
    })) {
      await sortButton(label).click();
      await page.locator(".oc-sorted").filter({hasText: label === "Дата" ? "Дата" : /./}).waitFor();
      assert.equal(lastParams.get("sort"), key);
    }
    await page.getByLabel("Период с", {exact:true}).fill("2026-01-15");
    await page.getByLabel("По", {exact:true}).fill("2026-01-14");
    await text("Дата начала позже даты окончания.").waitFor();
    await page.getByLabel("По", {exact:true}).fill("2026-01-15");
    await text("1–25 из 60").waitFor();
    await choose("Канал продаж", "Channel 2");
    await text("1–10 из 10").waitFor();
    await choose("Страна", "Австралия");
    await choose("Статус заказа", "Не указано");
    await text("1–1 из 1").waitFor();
    await text("Test buyer 59").waitFor();
    await page.reload();
    await text("1–1 из 1").waitFor();
    assert.equal(lastParams.get("status"), "");
    assert.equal(lastParams.get("country"), "Австралия");
    assert.equal(lastParams.get("project"), "Channel 2");
    assert.equal(lastParams.get("date_from"), lastParams.get("date_to"));
    await page.getByLabel("Поиск заказов").fill("1001");
    await button("Найти").click();
    await page.locator(".oc-empty").filter({hasText: "Нет заказов по выбранным условиям"}).waitFor();
    await button("Показать все заказы").click();
    await text("1–25 из 60").waitFor();
    await page.getByLabel("Заказов на странице").selectOption("50");
    await text("1–50 из 60").waitFor();
    const search = page.getByLabel("Поиск заказов");
    assert.match(await search.getAttribute("placeholder"), /трек-номер/);
    await page.locator(".oc-pager").getByText("2", { exact: true }).click();
    await text("51–60 из 60").waitFor();
    for (const [term, i] of [[rows[56].tracking, 56], [rows[57].tracking, 57], ["450067", 56]]) {
      await search.fill(" " + term + " ");
      await search.press("Enter");
      await text("1–1 из 1").waitFor();
      await rowFor(i).locator(".oc-track").getByText(rows[i].tracking, {exact: true}).waitFor();
      assert.equal(await rowFor(i).locator(".oc-track").innerText(), rows[i].tracking);
      assert.equal(await rowFor(i).locator(".delivery-badge").count(), 0, "external tracking number");
      assert.doesNotMatch(await rowFor(i).innerText(), /Квитанция|Тариф не сохранён/);
      assert.equal(lastParams.get("q"), term);
      assert.equal(lastParams.get("page"), "1");
    }
    await page.getByLabel("Поиск заказов").fill("1059");
    await button("Найти").click();
    await text("1–1 из 1").waitFor();
    await text("Test buyer 59").click();
    // Keep the native Navigation Timing API for the preceding scroll restoration check.
    await page.clock.install();
    await text("TEST-PART").waitFor();
    await page.reload();
    await text("TEST-PART").waitFor();
    await text("1–1 из 1").waitFor();
    assert.equal(await search.inputValue(), "1059");
    assert.equal(lastParams.get("page_size"), "50");
    assert.equal(lastParams.get("q"), "1059");
    await page.getByRole("dialog").getByText("Заказ WEB-9", {exact: true}).waitFor();
    await button("Закрыть заказ").click();
    await button("Сбросить поиск").click();
    await text("1–50 из 60").waitFor();
    failed = true;
    await button("Обновить").click();
    await text("Нет ответа от 1С").waitFor();
    failed = false;
    await button("Обновить").click();
    await text("Нет ответа от 1С").waitFor({ state: "hidden" });
    for (const width of [1366, 390]) {
      await page.setViewportSize({ width, height: 850 });
      const scroll = await page.locator(".oc-scroll").evaluate(el => [el.clientWidth, el.scrollWidth]);
      assert.equal(scroll[0], scroll[1], "list overflow at " + width);
      if (process.env.PREVIEW_DIR) {
        await fs.mkdir(process.env.PREVIEW_DIR, { recursive: true });
        await page.screenshot({path: path.join(process.env.PREVIEW_DIR, "orders-" + width + ".png")});
      }
    }
    await button("Фильтры").click();
    await choose("Канал продаж", "Channel 0");
    await text("1–25 из 25").waitFor();
    await page.getByLabel("Сортировка", {exact:true}).selectOption("amount");
    await button("По убыванию").click();
    await button("По возрастанию").waitFor();
    const before = detailReads;
    assert.equal(await rowFor(0).locator(".oc-channels button").count(), 2);
    await rowFor(0).getByRole("button", {name:"Диалог в почте"}).click();
    await jump("/mail?conversation=mail-1", "1–25 из 25");
    assert.equal(lastParams.get("project"), "Channel 0");
    assert.equal(lastParams.get("sort"), "amount");
    assert.equal(detailReads, before);
    Object.assign(rows[0], {
      ems_tracking: "EG000000003KR", ems_delivery: { ...pending, document_id: emsId },
      fedex_tracking: "100000000003", fedex_delivery: { ...delivered, document_id: fedexId },
      latest_tracking: "EG000000003KR", latest_delivery: { ...pending, document_id: emsId },
      latest_fees: { KRW: "120000", USD: "90" },
    });
    await button("Обновить").click();
    const listed = rowFor(0).locator(".oc-track .delivery-badge");
    await rowFor(0).getByText("Ждём статус", { exact: true }).waitFor();
    assert.equal(await listedFee(0), "Квитанция 120 000 ₩ $90.00");
    const timeline = page.getByRole("dialog", { name: "История статусов" });
    assert.deepEqual(historyReads, [], "history must load only on demand");
    await listed.press("Enter");
    await timeline.getByText("Сохранённых статусов пока нет.").waitFor();
    await timeline.getByRole("button", { name: "Закрыть историю статусов" }).click();
    assert.equal(detailReads, before, "history must not open the order");
    assert.equal(await listed.evaluate(el => document.activeElement === el), true);
    await text("Test buyer 0").click();
    await text("TEST-PART").waitFor();
    assert.equal(await page.locator(".oc-detail").evaluate(el => el.scrollWidth - el.clientWidth), 0);
    assert.deepEqual(await tracks(), ["EG000000003KR"]);
    await toggleReceipts.click();
    assert.deepEqual(await tracks(), ["EG000000003KR", "100000000003"]);
    assert.ok(await receipts.evaluateAll(items => items.every(el => el.scrollWidth <= el.clientWidth + 1)),
      "receipt history overflows the mobile order");
    await receipts.last().getByRole("button", {name: /История статусов · 100000000003/}).click();
    await timeline.getByText("Принято").waitFor();
    assert.deepEqual(await timeline.locator("li strong").allTextContents(), ["Доставлено", "В пути", "Принято"]);
    assert.match(await timeline.locator("li").last().innerText(), /на момент запуска истории/);
    assert.equal(await timeline.locator("li").first().locator("time").first().getAttribute("datetime"), delivered.event_at);
    assert.equal(await timeline.locator("li").nth(1).locator("time").count(), 1);
    assert.match(await timeline.locator("li").nth(1).innerText(), /Получено в ERP/);
    assert.ok(await timeline.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    if (process.env.PREVIEW_DIR) {
      await page.screenshot({path: path.join(process.env.PREVIEW_DIR, "tracking-history.png")});
    }
    await page.keyboard.press("Escape");
    await timeline.waitFor({state: "hidden"});
    assert.deepEqual(await tracks(), ["EG000000003KR", "100000000003"], "Escape closed the order");
    await toggleReceipts.click();
    const shown = receipts.locator(".delivery-badge");
    const onecReads = detailReads;
    assert.equal(await shown.innerText(), "Ждём статус");
    assert.deepEqual(statusReads, []);
    await page.clock.fastForward(76_000);
    await page.locator('.oc-detail [data-status="in_transit"]').waitFor();
    assert.equal(await listed.innerText(), "В пути");
    assert.deepEqual(statusReads, [[emsId]]);
    const failure = page.waitForResponse(r => r.url().endsWith("/shipment-statuses") && r.status() === 503);
    await page.clock.fastForward(301_000);
    await failure;
    assert.equal(await shown.innerText(), "В пути");
    await page.clock.fastForward(301_000);
    await receipts.locator('[data-status="delivered"]').waitFor();
    assert.equal(await listed.innerText(), "Доставлено");
    await shown.click();
    await timeline.getByRole("alert").waitFor();
    assert.doesNotMatch(await timeline.innerText(), /Другая квитанция/);
    await timeline.getByRole("button", {name: "Повторить"}).click();
    await timeline.getByText("Доставлено").waitFor();
    await page.keyboard.press("Escape");
    await timeline.waitFor({state: "hidden"});
    assert.ok(await shown.isVisible(), "Escape after retry must leave the order open");
    assert.deepEqual(historyReads, [emsId, fedexId, emsId, emsId]);
    await page.clock.fastForward(301_000);
    assert.deepEqual(statusReads, [[emsId], [emsId], [emsId]]);
    assert.equal(detailReads, onecReads);
    assert.deepEqual(errors, []);
    console.log("OK: navigation, pages, search, details, rate selection, FedEx DAP/DDP, EMS and Premium, reissue, tracking and 1C retry, desktop and mobile");
  } catch (e) {
    console.error(errors, (await page.locator("body").innerText()).slice(0, 400));
    throw e;
  } finally { files.close(); await browser.close(); }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
