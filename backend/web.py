import json
import secrets
from decimal import Decimal

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates

from .catalog import LABELS
from .database import ROOT, SessionLocal
from .site import SITE
from .security import csrf_token
from .orders import expire, CANCELED
from .notify import notify_order

templates = Jinja2Templates(directory=ROOT / "templates")


def rub(value):
    amount = Decimal(value)
    return f"{amount:,.2f}".replace(",", " ").removesuffix(".00").replace(".", ",") + " ₽"


def spec(value):
    if isinstance(value, dict):
        return ", ".join(f"{key}: {v}" for key, v in value.items())
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return value if value is not None else "Данные не добавлены"


templates.env.filters.update(rub=rub, spec=spec)



def database():
    with SessionLocal() as db:
        yield db


def render(request, name, status_code=200, **context):
    if request.url.path in ("/", "/builds", "/configurator") and "buyer" not in request.session:
        request.session["buyer"] = secrets.token_urlsafe(32)
    return templates.TemplateResponse(request=request, name=name, status_code=status_code,
                                      context={"csrf": csrf_token(request), "site": SITE, "labels": LABELS, **context})


async def json_body(request: Request):
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Ожидается JSON.")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 16384:
            raise HTTPException(413, "Запрос слишком большой.")
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise HTTPException(400, "Некорректный JSON.") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "Ожидается объект.")
    return data


def expire_and_notify():
    with SessionLocal() as db:
        ids = expire(db)
    for order_id in ids:
        notify_order(order_id, CANCELED)
