import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import delete, select, update

from .catalog import compatibility, price_value, quote_revision, selection, snapshot
from .database import begin_write
from .models import Component, Order, OrderEvent, Reservation, utcnow

NEW = "Новый"
WAIT = "Ожидает предоплату"
WORK = "В работе"
ASSEMBLY = "Сборка"
CONTACT = "Требуется связь"
READY = "Готов"
DONE = "Передан"
CANCELED = "Отменён"
TRANSITIONS = {
    NEW: (WAIT, WORK, CONTACT, CANCELED),
    WAIT: (WORK, CONTACT, CANCELED),
    WORK: (WAIT, ASSEMBLY, CONTACT, READY, CANCELED),
    ASSEMBLY: (CONTACT, READY, CANCELED),
    CONTACT: (WAIT, WORK, ASSEMBLY, READY, CANCELED),
    READY: (CONTACT, DONE, CANCELED),
    DONE: (),
    CANCELED: (),
    "Выполнен": (),
}
UNPAID = "Не оплачено"
PENDING = "Ожидается предоплата"
DEPOSIT = "Предоплата получена"
PARTIAL = "Оплачено частично"
PAID = "Оплачено полностью"
REFUNDING = "Возврат выполняется"
REFUNDED = "Возвращено"
PAYMENT_TRANSITIONS = {
    UNPAID: (PENDING, DEPOSIT, PARTIAL, PAID),
    PENDING: (UNPAID, DEPOSIT, PARTIAL, PAID),
    DEPOSIT: (PARTIAL, PAID, REFUNDING),
    PARTIAL: (PARTIAL, PAID, REFUNDING),
    PAID: (REFUNDING,),
    REFUNDING: (REFUNDED,),
    REFUNDED: (),
}
RESERVE_HOURS = min(168, max(1, int(os.getenv("RESERVE_HOURS") or "24")))
RECOVERY_HOURS = 168


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def phone_number(value):
    if not isinstance(value, str) or not re.fullmatch(r"\+?[0-9 ()-]{10,25}", value.strip()):
        raise HTTPException(400, "Укажите телефон с кодом страны (10–15 цифр).")
    digits = re.sub(r"\D", "", value)
    if not 10 <= len(digits) <= 15:
        raise HTTPException(400, "Укажите телефон с кодом страны (10–15 цифр).")
    if len(digits) == 11 and digits.startswith("8") and not value.strip().startswith("+"):
        digits = "7" + digits[1:]
    return "+" + digits


def add_event(db, order, kind, old, new, author, comment="", amount=None):
    db.add(OrderEvent(order_id=order.id, kind=kind, old_value=old, new_value=new,
                      author=author, comment=comment, amount=amount))


def create(db, data, session, allow_demo):
    name, telegram = data.get("customer_name"), data.get("telegram", "")
    if not isinstance(name, str) or not 2 <= len(name.strip()) <= 100 or any(ord(c) < 32 for c in name):
        raise HTTPException(400, "Укажите имя от 2 до 100 символов.")
    if not isinstance(telegram, str) or (telegram.strip() and not re.fullmatch(r"@?[A-Za-z0-9_]{5,32}", telegram.strip())):
        raise HTTPException(400, "Укажите имя пользователя Telegram или оставьте поле пустым.")
    phone = phone_number(data.get("phone"))
    if data.get("consent") is not True:
        raise HTTPException(400, "Без согласия на обработку персональных данных заказ принять нельзя.")
    browser = session.setdefault("buyer", secrets.token_urlsafe(32))
    request_id = data.get("request_id")
    ref = None
    if request_id is not None:
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", request_id):
            raise HTTPException(400, "Откройте форму заказа заново.")
        ref = digest(f"{browser}:{request_id}")
    begin_write(db)
    code = (base64.urlsafe_b64encode(hmac.digest(os.environ["SECRET_KEY"].encode(), ref.encode(), "sha256")[:24])
            .decode() if ref else secrets.token_urlsafe(24))
    if ref:
        previous = db.scalar(select(Order).where(Order.checkout_ref == ref))
        if previous:
            recoverable = (previous.browser_hash == digest(browser) and previous.recovery_hash == digest(code)
                           and previous.recovery_until > utcnow())
            return previous, code if recoverable else None, False
    build, items, amount = selection(db, data, lock=True)
    report = compatibility(db, items)
    if report["errors"]:
        raise HTTPException(400, " ".join(report["errors"]))
    if "expected_total" in data:
        try:
            unchanged = amount == price_value(data["expected_total"])
        except ValueError:
            unchanged = False
        if not unchanged:
            raise HTTPException(409, "Цена изменилась. Откройте форму заказа заново.")
    if "quote_revision" in data and data["quote_revision"] != quote_revision(build, items, amount):
        raise HTTPException(409, "Состав или характеристики изменились. Откройте форму заказа заново.")
    demo = bool(build and build.demo) or any(item.demo for item in items)
    if demo and not allow_demo:
        raise HTTPException(409, "Демонстрационные позиции доступны для заказа в режиме разработки.")
    now = utcnow()
    details = {"components": snapshot(items), "demo": demo, "compatibility": report,
               "consent": {"policy": "/privacy", "accepted": True, "at": now.isoformat() + "Z"}}
    if build:
        details["build_name"] = build.name
    order = Order(customer_name=name.strip(), phone=phone, telegram=telegram.strip().lstrip("@") or None,
                  type=data["type"], details_json=details, total_price=amount, browser_hash=digest(browser),
                  checkout_ref=ref, recovery_hash=digest(code), recovery_until=now + timedelta(hours=RECOVERY_HOURS),
                  reserve_until=now + timedelta(hours=RESERVE_HOURS),
                  verified_phone=phone if session.get("verified_phone") == phone else None)
    db.add(order)
    db.flush()
    for item in sorted(items, key=lambda i: i.id):
        changed = db.execute(update(Component).where(Component.id == item.id, Component.stock_quantity > 0)
                             .values(stock_quantity=Component.stock_quantity - 1))
        if changed.rowcount != 1:
            raise HTTPException(409, f"Нет в наличии: {item.name}.")
        db.add(Reservation(order_id=order.id, component_id=item.id))
    add_event(db, order, "order", None, NEW, "Покупатель")
    add_event(db, order, "payment", None, UNPAID, "Система")
    db.commit()
    return order, code, True


def release(db, order, restore):
    if restore:
        query = select(Reservation).where(Reservation.order_id == order.id).order_by(Reservation.component_id)
        for line in db.scalars(query):
            db.execute(update(Component).where(Component.id == line.component_id)
                       .values(stock_quantity=Component.stock_quantity + line.quantity))
    db.execute(delete(Reservation).where(Reservation.order_id == order.id))
    order.reserve_until = None


def expire(db):
    now = utcnow()
    query = select(Order).where(Order.reserve_until <= now, Order.paid_amount == 0).order_by(Order.id)
    # Avoid a write transaction on the recurring check if no reservation is due.
    if db.scalar(query.with_only_columns(Order.id).limit(1)) is None:
        return []
    db.rollback()
    begin_write(db)
    expired = list(db.scalars(query.with_for_update()))
    for order in expired:
        release(db, order, restore=True)
        add_event(db, order, "order", order.status, CANCELED, "Система", "Истёк срок резерва.")
        clear_pending_payment(db, order, "Система", "Истёк срок резерва.")
        order.status = CANCELED
    ids = [order.id for order in expired]
    db.commit()
    return ids


def clear_pending_payment(db, order, author, comment):
    if order.payment_status == PENDING:
        add_event(db, order, "payment", PENDING, UNPAID, author, comment, order.paid_amount)
        order.payment_status = UNPAID


def change_status(db, order, status, author, comment):
    if status not in TRANSITIONS.get(order.status, ()):
        raise HTTPException(400, "Недопустимый переход статуса заказа.")
    if status == DONE and order.payment_status != PAID and order.total_price > 0:
        raise HTTPException(409, "Перед передачей подтвердите полную оплату.")
    if status in (CANCELED, DONE):
        release(db, order, restore=status == CANCELED)
    if status == CANCELED:
        clear_pending_payment(db, order, author, comment)
    add_event(db, order, "order", order.status, status, author, comment)
    order.status = status


def change_payment(db, order, status, raw_amount, author, comment):
    if status not in PAYMENT_TRANSITIONS.get(order.payment_status, ()):
        raise HTTPException(400, "Недопустимый переход статуса оплаты.")
    if order.status == CANCELED and status not in (REFUNDING, REFUNDED):
        raise HTTPException(409, "Для отменённого заказа доступны только отметки возврата.")
    if status in (REFUNDING, REFUNDED) and order.status not in (CANCELED, DONE, "Выполнен"):
        raise HTTPException(409, "Отметка возврата доступна после отмены или передачи заказа.")
    if status in (DEPOSIT, PARTIAL, PAID):
        try:
            amount = price_value(raw_amount)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        if not order.paid_amount <= amount <= order.total_price or amount <= 0 or (
                order.payment_status == PARTIAL and amount == order.paid_amount):
            raise HTTPException(400, "Укажите накопленную подтверждённую сумму от текущей оплаты до суммы заказа.")
        if (amount == order.total_price) != (status == PAID):
            raise HTTPException(400, "Полная оплата должна совпадать с суммой заказа.")
        order.paid_amount = amount
        order.reserve_until = None
    elif status == REFUNDED:
        order.paid_amount = Decimal("0.00")
    add_event(db, order, "payment", order.payment_status, status, author, comment, order.paid_amount)
    order.payment_status = status


def owned(request, order):
    browser = request.session.get("buyer")
    phone = request.session.get("verified_phone")
    return (browser and order.browser_hash == digest(browser)) or (phone and order.verified_phone == phone)
