"""Submit one RFC 5322 reply to the connected Gmail mailbox."""
import asyncio
import base64
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate

import httpx

from app.integrations.channels.wazzup import IntegrationError
from app.integrations.gmail import BASE, GmailMailbox


def clean_header(value):
    return " ".join(str(value or "").splitlines()).strip()


def reply_message(sender, recipient, message_id, parent, body, attachment=None):
    letter = EmailMessage(policy=SMTP)
    letter["From"] = sender
    letter["To"] = recipient
    subject = clean_header(parent.get("subject"))
    letter["Subject"] = subject if parent.get("new_message") or subject.lower().startswith("re:") else "Re: " + subject
    letter["Message-ID"] = message_id
    letter["Date"] = formatdate(usegmt=True)
    previous = clean_header(parent.get("rfc_id"))
    if re.fullmatch(r"<[^\s<>]+>", previous):
        letter["In-Reply-To"] = previous
        refs = re.findall(r"<[^\s<>]+>", clean_header(parent.get("references")))
        letter["References"] = " ".join(dict.fromkeys([*refs[-15:], previous]))
    signature = parent.get("signature") or ""
    if signature and (body.rstrip().casefold().endswith(signature.strip().casefold()) or (
        re.search(r"\bbest\s+regards\b", " ".join(body.rstrip().splitlines()[-3:]), re.I)
        and re.match(r"\s*best\s+regards\b", signature, re.I)
    )):
        signature = ""
    content = body + ("\n\n" + signature if signature else "")
    if parent.get("exact_template"):
        # Preserve the approved body's whitespace on the wire, before the signatures.
        letter.set_content(content.encode("utf-8"), maintype="text", subtype="plain", params={"charset": "utf-8"})
    else:
        letter.set_content(content)
    if attachment:
        filename, mime, data = attachment
        major, _, minor = mime.partition("/")
        letter.add_attachment(data, maintype=major or "application", subtype=minor or "octet-stream",
                              filename=clean_header(filename))
    return letter


def smtp_submit(mailbox, letter):
    submitted = False
    client = None
    try:
        client = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15, context=ssl.create_default_context())
        client.login(mailbox.email, mailbox._password)
        submitted = True
        client.send_message(letter)
    except smtplib.SMTPAuthenticationError:
        raise IntegrationError("gmail_auth") from None
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPResponseException):
        raise IntegrationError("gmail_rejected") from None
    except (OSError, smtplib.SMTPException):
        raise IntegrationError("gmail_unknown" if submitted else "gmail_unavailable", ambiguous=submitted) from None
    finally:
        if client:
            client.close()


async def submit(gmail, letter, thread_id):
    if isinstance(gmail, GmailMailbox):
        payload = {"raw": base64.urlsafe_b64encode(letter.as_bytes()).decode("ascii")}
        if thread_id:
            payload["threadId"] = thread_id
        try:
            response = await gmail.client.post(BASE + "/messages/send", headers=gmail.auth, json=payload)
        except httpx.HTTPError:
            raise IntegrationError("gmail_unknown", ambiguous=True) from None
        if response.status_code >= 500:
            raise IntegrationError("gmail_unknown", ambiguous=True)
        if not response.is_success:
            raise IntegrationError("gmail_auth" if response.status_code in (401, 403) else "gmail_rejected")
    else:
        await asyncio.to_thread(smtp_submit, gmail, letter)


def rfc_message_id(ident):
    from app.core.config import config
    return "<erp-" + ident + "@" + config().public_url.split("://")[1] + ">"


def local_message_id(value):
    match = re.fullmatch(r"<erp-([0-9a-f-]{36})@[^<>]+>", value or "")
    return match[1] if match and rfc_message_id(match[1]) == value else None
