import re
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select, update

from . import sms
from .database import begin_write
from .models import Message, Order, utcnow
from .orders import RECOVERY_HOURS, digest, owned, phone_number
from .security import check_csrf, client_key, rate_limit
from .web import database, render

router = APIRouter()


def customer_order(request, db, order_id):
    order = db.get(Order, order_id)
    if order is None or not owned(request, order):
        raise HTTPException(404)
    return order


def chat_view(db, order, before=0):
    query = select(Message).where(Message.order_id == order.id)
    if before:
        query = query.where(Message.id < before)
    batch = list(db.scalars(query.order_by(Message.id.desc()).limit(51)))
    messages = list(reversed(batch[:50]))
    return {"order": order, "messages": messages, "latest": messages[-1].id if messages else 0,
            "older": len(batch) > 50}



def chat_state(db, order):
    latest = db.scalar(select(func.max(Message.id)).where(Message.order_id == order.id)) or 0
    return {"latest": latest, "status": order.status, "payment": order.payment_status}


def post_message(db, order, staff, author, value):
    value = str(value or "").strip()
    if not 1 <= len(value) <= 2000:
        raise HTTPException(400, "Введите сообщение длиной до 2000 символов.")
    db.add(Message(order_id=order.id, staff=staff, author=author, text=value))
    db.commit()


def mark_read(db, order, staff, latest):
    if latest.isdecimal() and len(latest) <= 10:
        db.execute(update(Message).where(Message.order_id == order.id, Message.staff != staff,
                                        Message.id <= int(latest), Message.read_at.is_(None))
                   .values(read_at=utcnow()))
        db.commit()


@router.get("/orders")
def orders_page(request: Request, db=Depends(database)):
    buyer, phone = request.session.get("buyer"), request.session.get("verified_phone")
    filters = []
    if buyer:
        filters.append(Order.browser_hash == digest(buyer))
    if phone:
        filters.append(Order.verified_phone == phone)
    orders = list(db.scalars(select(Order).where(or_(*filters)).order_by(Order.id.desc()))) if filters else []
    unread = dict(db.execute(select(Message.order_id, func.count()).where(
        Message.order_id.in_([o.id for o in orders]), Message.staff.is_(True), Message.read_at.is_(None))
        .group_by(Message.order_id)).all()) if orders else {}
    return render(request, "orders.html", orders=orders, sms_available=sms.provider() is not None,
                  unread=unread, verified=bool(phone))


@router.post("/orders/recover")
async def recover(request: Request, db=Depends(database)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    rate_limit(("recover", client_key(request)), 8, 600)
    code = str(form.get("code", "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32}", code):
        raise HTTPException(400, "Проверьте код доступа.")
    begin_write(db)
    order = db.scalar(select(Order).where(Order.recovery_hash == digest(code),
                                          Order.recovery_until > utcnow()).with_for_update())
    if order is None:
        raise HTTPException(400, "Код уже использован, неверен или просрочен.")
    browser = request.session.setdefault("buyer", secrets.token_urlsafe(32))
    order.browser_hash = digest(browser)
    order.recovery_hash = None
    order.recovery_until = None
    order_id = order.id
    db.commit()
    return RedirectResponse(f"/orders/{order_id}", 303)


@router.post("/orders/phone/{action}")
async def phone_access(action: str, request: Request, db=Depends(database)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    rate_limit(("sms", client_key(request)), 20, 600)
    if action == "send":
        phone = phone_number(form.get("phone"))
        rate_limit(("sms-send", digest(phone)), 3, 900)
        await sms.send(request, db, phone)
    elif action == "verify":
        sms.verify(request, db, str(form.get("code", "")))
        if request.session.get("buyer"):
            phone = request.session["verified_phone"]
            db.execute(update(Order).where(Order.browser_hash == digest(request.session["buyer"]),
                                           Order.phone == phone).values(verified_phone=phone))
            db.commit()
    else:
        raise HTTPException(404)
    return RedirectResponse("/orders", 303)


@router.post("/orders/logout")
async def logout(request: Request):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    for field in ("buyer", "verified_phone", "sms"):
        request.session.pop(field, None)
    return RedirectResponse("/orders", 303)


@router.get("/orders/{order_id}")
def order_page(order_id: int, request: Request, before: int = 0, db=Depends(database)):
    return render(request, "order.html", staff=False, **chat_view(db, customer_order(request, db, order_id), before))


@router.post("/orders/{order_id}/recovery-code")
async def renew_code(order_id: int, request: Request, db=Depends(database)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    rate_limit(("new-code", client_key(request)), 8, 600)
    begin_write(db)
    order = db.get(Order, order_id, with_for_update=True)
    if not order or not owned(request, order):
        raise HTTPException(404)
    code = secrets.token_urlsafe(24)
    order.recovery_hash, order.recovery_until = digest(code), utcnow() + timedelta(hours=RECOVERY_HOURS)
    db.commit()
    return render(request, "recovery.html", code=code, order_id=order_id)


@router.get("/orders/{order_id}/state")
def state(order_id: int, request: Request, db=Depends(database)):
    return chat_state(db, customer_order(request, db, order_id))


@router.post("/orders/{order_id}/messages")
async def message(order_id: int, request: Request, db=Depends(database)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    order = customer_order(request, db, order_id)
    rate_limit(("chat", client_key(request), order_id), 15, 60)
    post_message(db, order, False, "Покупатель", form.get("message"))
    return RedirectResponse(f"/orders/{order_id}#chat", 303)


@router.post("/orders/{order_id}/read")
async def read(order_id: int, request: Request, db=Depends(database)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    mark_read(db, customer_order(request, db, order_id), False, str(form.get("latest", "")))
    return {"ok": True}
