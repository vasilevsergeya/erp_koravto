"""Fetch recent and historical pages using stable Gmail message IDs."""
import asyncio

from app.integrations.gmail import GmailError, addresses, describe, header_values
from app.integrations.gmail_imap import FIELDS, GmailImapMailbox, load_text, metadata_message


def normalize(raw, mailbox, tid, provider_id):
    single = describe({"id": tid, "messages": [raw]}, mailbox, full=True)
    if not single or not single["contacts"]:
        return None
    msg = single["messages"][0]
    headers = raw["payload"]
    msg.update(provider_id=provider_id, contacts=single["contacts"], thread_id=tid,
               rfc_id=next(iter(header_values(headers, "Message-ID")), ""),
               references=next(iter(header_values(headers, "References")), ""))
    targets = addresses(header_values(headers, "Reply-To"))
    msg["reply_to"] = targets[0]["email"] if not msg["outgoing"] and len(targets) == 1 else None
    return msg


def imap_batch(client, info, mailbox, state, recent):
    validity = int(info[b"UIDVALIDITY"])
    newest = int(info[b"UIDNEXT"]) - 1
    if state.get("validity") != validity:
        state = {"validity": validity, "high": newest, "older": newest}
        recent = False
    high = state["high"]
    if recent:
        lo, hi = high + 1, min(high + 256, newest)
    else:
        hi = state["older"]
        lo = max(1, hi - 255)
    if hi < lo:
        return [], state
    ids = sorted(client.search(["UNDELETED", "UNDRAFT", "UID", f"{lo}:{hi}"]), reverse=not recent)
    batch = ids[:12]
    rows = client.fetch(batch, [*FIELDS, "X-GM-MSGID", "BODYSTRUCTURE"]) if batch else {}
    letters = []
    for uid in batch:
        if uid not in rows:
            continue
        row = rows[uid]
        msg = normalize(metadata_message(uid, row), mailbox, format(row[b"X-GM-THRID"], "x"),
                        format(row[b"X-GM-MSGID"], "x"))
        if msg:
            try:
                load_text(client, {uid: row}, [msg])
            except GmailError as exc:
                if str(exc) != "too_large":
                    raise
                msg["text"] = "Текст письма превышает лимит просмотра в ERP."
            letters.append(msg)
    boundary = batch[-1] if len(ids) > len(batch) else hi if recent else lo
    return letters, {**state, **({"high": boundary} if recent else {"older": boundary - 1})}


async def read_page(gmail, mailbox, state, recent):
    if isinstance(gmail, GmailImapMailbox):
        return await gmail.run(imap_batch, state, recent)
    state = dict(state)
    poll = recent and "anchor" in state
    page = state.get("poll_page" if poll else "back_page")
    params = {"maxResults": 12, "q": "-in:drafts -in:chats -in:trash -in:spam"}
    if page:
        params["pageToken"] = page
    result = await gmail.get("/messages", params)
    ids = [item["id"] for item in result.get("messages", [])]
    first = ids[0] if ids else ""
    cursor = result.get("nextPageToken")
    if poll:
        state.setdefault("new_anchor", first)
        if state["anchor"] in ids:
            ids = ids[:ids.index(state["anchor"])]
            cursor = None
        if cursor:
            state["poll_page"] = cursor
        else:
            state.pop("poll_page", None)
            state["anchor"] = state.pop("new_anchor") or state["anchor"]
    else:
        state.setdefault("anchor", first)
        state.update(back_page=cursor, older=bool(cursor))
    limit = asyncio.Semaphore(3)

    async def read(ident):
        async with limit:
            try:
                item = await gmail.get("/messages/" + ident, {"format": "full"})
            except GmailError as exc:
                if str(exc) == "not_found":
                    return None
                raise
            await gmail.load_text_bodies([item])
            return normalize(item, mailbox, item["threadId"], ident)

    return [msg for msg in await asyncio.gather(*(read(i) for i in ids)) if msg], state


def imap_raw(client, info, mailbox, ident):
    ids = client.search(["X-GM-MSGID", str(int(ident, 16))])
    if len(ids) != 1:
        raise GmailError("not_found")
    uid = ids[0]
    if client.fetch([uid], ["RFC822.SIZE"])[uid][b"RFC822.SIZE"] > 24 * 1024 * 1024:
        raise GmailError("too_large")
    return client.fetch([uid], ["BODY.PEEK[]"])[uid][b"BODY[]"]


async def attachment_data(gmail, ident, filename, occurrence):
    import base64
    from email import policy
    from email.parser import BytesParser
    if isinstance(gmail, GmailImapMailbox):
        raw = await gmail.run(imap_raw, ident)
    else:
        item = await gmail.get("/messages/" + ident, {"format": "raw"})
        raw = base64.urlsafe_b64decode(item["raw"] + "===")
    msg = await asyncio.to_thread(BytesParser(policy=policy.default).parsebytes, raw)
    for part in msg.walk():
        if part.get_filename() == filename:
            if not occurrence:
                return part.get_payload(decode=True) or b""
            occurrence -= 1
    raise GmailError("not_found")
