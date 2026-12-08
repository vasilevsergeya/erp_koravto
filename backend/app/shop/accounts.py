import hmac
import secrets
from email.message import EmailMessage

from fastapi import HTTPException
from sqlalchemy import select

from app.api.auth import rate_limit
from app.core.config import config
from app.core.security import token_hash
from app.core.settings import direct_secret, redis_client
from app.integrations.gmail_imap import imap_credentials
from app.integrations.mail_delivery import smtp_submit
from app.models import Customer, CustomerIdentity, uid
from app.services.customers import structure_lock
from app.services.notifications import smtp_send, smtp_settings

COOKIE = "__Secure-shop_session"


def customer_for(db, email, name):
    structure_lock(db)
    ident = db.scalar(
        select(CustomerIdentity).where(
            CustomerIdentity.type == "email", CustomerIdentity.value == email
        )
    )
    if ident:
        return db.get(Customer, ident.customer_id)
    customer = Customer(name=name or email)
    db.add(customer)
    db.flush()
    db.add(
        CustomerIdentity(
            type="email", value=email, customer_id=customer.id, source="shop", verified=False
        )
    )
    db.flush()
    return customer


def signed_in(db, request, required=True):
    token = request.cookies.get(COOKIE, "")
    email = redis_client.get("shop:session:" + token_hash(token)) if token else None
    email = email.decode() if isinstance(email, bytes) else email
    identity = (
        db.scalar(
            select(CustomerIdentity).where(
                CustomerIdentity.type == "email", CustomerIdentity.value == email
            )
        )
        if email
        else None
    )
    if not identity and required:
        raise HTTPException(401, "Sign in to your account")
    return identity


def throttle(request, action, limit, seconds):
    rate_limit(
        "shop:" + action + ":" + (request.client.host if request.client else "unknown"),
        limit,
        seconds,
    )


def challenge(db, email, request):
    throttle(request, "mail", 10, 900)
    key = token_hash(email)
    rate_limit("shop:mail:" + key, 3, 900)
    code = str(secrets.randbelow(100000000)).zfill(8)
    digest = hmac.digest(
        bytes.fromhex(config().secret_key), (email + ":" + code).encode(), "sha256"
    ).hex()
    redis_client.setex("shop:code:" + key, 600, digest)
    cfg = smtp_settings(db)
    gmail = direct_secret(db, "gmail.credentials")
    db.commit()
    body = f"Your Korean.parts sign-in code is {code}. It expires in 10 minutes."
    try:
        if cfg["host"] and cfg["from_email"]:
            smtp_send(cfg, email, "Your Korean.parts sign-in code", body, uid())
        else:
            mailbox = imap_credentials(gmail or "")
            if not mailbox:
                raise ValueError()
            letter = EmailMessage()
            letter["From"], letter["To"], letter["Subject"] = (
                mailbox.email,
                email,
                "Your Korean.parts sign-in code",
            )
            letter.set_content(body)
            smtp_submit(mailbox, letter)
    except Exception:
        raise HTTPException(503, "Email delivery unavailable. Try again later.") from None


def verify(db, email, code, request, response):
    throttle(request, "verify", 25, 600)
    key = token_hash(email)
    rate_limit("shop:verify:" + key, 8, 600)
    digest = hmac.digest(
        bytes.fromhex(config().secret_key), (email + ":" + code).encode(), "sha256"
    ).hex()
    ok = redis_client.eval(
        "if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0",
        1,
        "shop:code:" + key,
        digest,
    )
    if not ok:
        raise HTTPException(400, "Invalid or expired code")
    customer_for(db, email, email)
    db.commit()
    token = secrets.token_urlsafe(40)
    redis_client.setex("shop:session:" + token_hash(token), 86400 * 14, email)
    response.set_cookie(
        COOKIE,
        token,
        max_age=86400 * 14,
        secure=True,
        httponly=True,
        samesite="strict",
        path="/api/shop",
    )
