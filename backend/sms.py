"""Adapter contract for an owner-approved SMS gateway."""

import hashlib
import hmac
import logging
import os
import re
import secrets
from datetime import timedelta
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import delete

from .database import begin_write
from .models import SmsChallenge, utcnow
from .notify import live_mode

log = logging.getLogger("pc.sms")


class Provider(Protocol):
    async def send_code(self, phone: str, code: str) -> None: ...


class HttpGateway:
    def __init__(self, url, token):
        self.url = url
        self.token = token

    async def send_code(self, phone, code):
        try:
            async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
                response = await client.post(self.url, json={"phone": phone, "code": code},
                                             headers={"Authorization": f"Bearer {self.token}"})
                response.raise_for_status()
        except httpx.HTTPError:
            log.warning("SMS: шлюз недоступен или отклонил запрос")
            raise HTTPException(503, "SMS временно недоступны. Используйте код доступа к заказу.") from None


def provider() -> Provider | None:
    url, token = os.getenv("SMS_GATEWAY_URL", ""), os.getenv("SMS_GATEWAY_TOKEN", "")
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if live_mode() and parsed.scheme == "https" and parsed.hostname and not parsed.username and token:
        return HttpGateway(url, token)
    return None


def code_digest(phone, code, nonce):
    return hmac.new(os.environ["SECRET_KEY"].encode(), f"{nonce}:{phone}:{code}".encode(), hashlib.sha256).hexdigest()


async def send(request, db, phone):
    adapter = provider()
    if adapter is None:
        raise HTTPException(503, "Отправка SMS отключена. Доступ к заказу можно восстановить кодом.")
    code = f"{secrets.randbelow(1000000):06d}"
    nonce = secrets.token_urlsafe(24)
    await adapter.send_code(phone, code)
    begin_write(db)
    db.execute(delete(SmsChallenge).where(SmsChallenge.expires <= utcnow()))
    if request.session.get("sms"):
        db.execute(delete(SmsChallenge).where(SmsChallenge.id == request.session["sms"]))
    db.add(SmsChallenge(id=nonce, phone=phone, digest=code_digest(phone, code, nonce),
                        expires=utcnow() + timedelta(minutes=5)))
    db.commit()
    request.session["sms"] = nonce


def verify(request, db, code):
    nonce = request.session.get("sms")
    begin_write(db)
    challenge = db.get(SmsChallenge, nonce, with_for_update=True) if nonce else None
    if challenge and challenge.expires > utcnow() and challenge.attempts < 5:
        valid = re.fullmatch(r"[0-9]{6}", code) and hmac.compare_digest(
            challenge.digest, code_digest(challenge.phone, code, nonce))
        if valid:
            phone = challenge.phone
            db.delete(challenge)
            db.commit()
            request.session.pop("sms", None)
            request.session["verified_phone"] = phone
            return
        challenge.attempts += 1
        db.commit()
    raise HTTPException(400, "Код неверен, просрочен или исчерпаны попытки. При необходимости запросите новый.")
