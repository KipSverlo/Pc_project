import json
from datetime import date, datetime, timedelta
from threading import Lock
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from . import exchange
from .buyer import chat_state, chat_view, mark_read, post_message
from .catalog import FIELDS, compatibility, price_value, selected_components
from .database import begin_write
from .models import Category, Component, ExternalProduct, Message, Order, OrderEvent, ReadyBuild, Reservation, SyncRun, User
from .notify import live_mode, notify_order, telegram_configured
from .orders import PAYMENT_TRANSITIONS, TRANSITIONS, change_payment, change_status, digest, expire, CANCELED
from .security import check_csrf, client_key, passwords, rate_limit
from .web import database, render

router = APIRouter(prefix="/admin")
sync_lock = Lock()


def admin(request: Request, db=Depends(database)):
    user = db.get(User, request.session["uid"]) if request.session.get("uid") else None
    if not user or user.password_hash == "!" or request.session.get("auth") != digest(user.password_hash):
        raise HTTPException(303, headers={"Location": "/admin/login"})
    return user


@router.get("/login")
def login_page(request: Request):
    return render(request, "login.html", error=None)


@router.post("/login")
async def login(request: Request, db=Depends(database)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    rate_limit(("admin", client_key(request)), 15, 300)
    username, password = str(form.get("username", ""))[:80], str(form.get("password", ""))
    user = db.scalar(select(User).where(User.username == username))
    from starlette.concurrency import run_in_threadpool
    valid, upgraded = await run_in_threadpool(passwords.verify_and_update, password, user.password_hash) if (
        user and user.password_hash != "!" and len(password) <= 256) else (False, None)
    if not valid:
        return render(request, "login.html", error="Неверный логин или пароль", status_code=401)
    if upgraded:
        user.password_hash = upgraded
        db.commit()
    request.session.pop("csrf", None)
    request.session.update(uid=user.id, auth=digest(user.password_hash))
    return RedirectResponse("/admin", 303)


@router.post("/logout")
async def logout(request: Request, user=Depends(admin)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    request.session.pop("uid", None)
    request.session.pop("auth", None)
    request.session.pop("csrf", None)
    return RedirectResponse("/", 303)


@router.get("")
def dashboard(request: Request, number: str = "", day: str = "", status: str = "", payment: str = "",
              user=Depends(admin), db=Depends(database)):
    query = select(Order)
    if number:
        if not number.isdecimal() or len(number) > 9:
            raise HTTPException(400, "Номер заказа должен состоять из цифр.")
        query = query.where(Order.id == int(number))
    if day:
        try:
            start = datetime.combine(date.fromisoformat(day), datetime.min.time())
            end = start + timedelta(days=1)
        except (ValueError, OverflowError):
            raise HTTPException(400, "Укажите корректную дату.")
        query = query.where(Order.created_at >= start, Order.created_at < end)
    if status:
        query = query.where(Order.status == status)
    if payment:
        query = query.where(Order.payment_status == payment)
    orders = list(db.scalars(query.order_by(Order.id.desc()).limit(200)))
    unread = dict(db.execute(select(Message.order_id, func.count()).where(
        Message.order_id.in_([o.id for o in orders]), Message.staff.is_(False), Message.read_at.is_(None))
        .group_by(Message.order_id)).all())
    return render(request, "admin.html", components=db.scalars(select(Component)).all(),
                  categories=db.scalars(select(Category)).all(), builds=db.scalars(select(ReadyBuild)).all(),
                  orders=orders, telegram=telegram_configured(), unread=unread, statuses=TRANSITIONS,
                  payments=PAYMENT_TRANSITIONS, number=number, day=day, status=status, payment=payment,
                  sync_mode=exchange.mode(), runs=list(db.scalars(select(SyncRun).order_by(SyncRun.id.desc()).limit(15))))


def model_for(kind):
    if kind not in ("components", "builds"):
        raise HTTPException(404)
    return Component if kind == "components" else ReadyBuild


@router.get("/{kind}/edit/{item_id}")
def edit_page(kind: str, item_id: int, request: Request, user=Depends(admin), db=Depends(database)):
    item = db.get(model_for(kind), item_id) if item_id else None
    if item_id and not item:
        raise HTTPException(404)
    category = db.get(Category, item.category_id) if item and kind == "components" else None
    mapping = db.scalar(select(ExternalProduct).where(ExternalProduct.component_id == item_id)) if category else None
    return render(request, "edit.html", item=item, kind=kind, category=category, mapping=mapping,
                  categories=list(db.scalars(select(Category))), fields=FIELDS.get(category.name, ()) if category else (),
                  extra_specs={k: v for k, v in item.specs_json.items() if k not in FIELDS.get(category.name, ())}
                  if category else {})


def benchmark_rows(text):
    rows = json.loads(text or "[]")
    if not isinstance(rows, list) or len(rows) > 50:
        raise ValueError("Результаты FPS: ожидается JSON-массив до 50 записей.")
    validated = []
    for row in rows:
        keys = ("game", "model", "resolution", "settings", "conditions", "source", "updated")
        if not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not 1 <= len(row[k].strip()) <= 500
                                            for k in keys):
            raise ValueError("Для FPS заполните игру, модель, разрешение, настройки, условия, источник и дату.")
        date.fromisoformat(row["updated"])
        if not secure_url(row["source"]) or type(row.get("fps")) not in (float, int) or not 0 < row["fps"] <= 10000:
            raise ValueError("Проверьте FPS и HTTPS-ссылку на источник.")
        validated.append({**{k: row[k].strip() for k in keys}, "fps": row["fps"]})
    return validated


def secure_url(value):
    try:
        parsed = urlsplit(value)
        return parsed.scheme == "https" and bool(parsed.hostname) and not (parsed.username or parsed.password)
    except ValueError:
        return False


@router.post("/{kind}/save")
async def save(kind: str, request: Request, user=Depends(admin), db=Depends(database)):
    model = model_for(kind)
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    try:
        category = None
        begin_write(db)
        item_id = int(form.get("id", 0))
        item = db.get(model, item_id, with_for_update=True) if item_id else model()
        if item is None:
            raise ValueError("Запись не найдена.")
        name = str(form.get("name", "")).strip()
        url = str(form.get("image_url", "")).strip()
        if not 1 <= len(name) <= 200:
            raise ValueError("Укажите название до 200 символов.")
        if url and (len(url) > 1000 or not secure_url(url)):
            raise ValueError("Укажите HTTPS-ссылку на фото или оставьте поле пустым.")
        item.name, item.price, item.image_url = name, price_value(form.get("price")), url
        item.description = str(form.get("description", ""))[:5000]
        item.demo = form.get("demo") == "on"
        item.needs_review = form.get("needs_review") == "on"
        if kind == "components":
            category = db.get(Category, int(form.get("category_id", 0)))
            specs = json.loads(str(form.get("specs_json", "{}")))
            stock = int(form.get("stock_quantity", 0))
            if item_id and "expected_stock" in form and item.stock_quantity != int(form["expected_stock"]):
                raise HTTPException(409, "Остаток изменился. Откройте карточку заново и повторите правки.")
            if not category or not isinstance(specs, dict) or not 0 <= stock <= 100000:
                raise ValueError("Проверьте категорию, характеристики и остаток.")
            form_category = form.get("original_category")
            if item_id and form_category and str(category.id) != form_category:
                specs = {**item.specs_json, **specs}
            for key in FIELDS.get(category.name, ()):
                if f"spec_{key}" not in form or (form_category and str(category.id) != form_category):
                    continue
                value = str(form.get(f"spec_{key}", "")).strip()
                if not value:
                    specs.pop(key, None)
                    continue
                try:
                    specs[key] = json.loads(value)
                except ValueError:
                    specs[key] = value
            item.category_id, item.specs_json, item.stock_quantity = category.id, specs, stock
            item.benchmarks = benchmark_rows(str(form.get("benchmarks", "[]")))
        else:
            ids = json.loads(str(form.get("components_json", "[]")))
            report = compatibility(db, selected_components(db, ids, lock=True))
            if report["errors"]:
                raise ValueError(" ".join(report["errors"]))
            item.components_json = ids
        db.add(item)
        db.flush()
        ext = str(form.get("external_id", "")).strip()
        if category and ext:
            if len(ext) > 150 or item.demo:
                raise ValueError("Внешний ID до 150 символов доступен для обычного товара.")
            mapping = db.scalar(select(ExternalProduct).where(ExternalProduct.component_id == item.id))
            if mapping and (mapping.source != "1c" or mapping.external_id != ext):
                raise ValueError("Товар уже связан с другим внешним ID.")
            if not mapping:
                db.add(ExternalProduct(source="1c", external_id=ext, component_id=item.id))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Запись конфликтует с существующим товаром или связью 1С.") from None
    except (ValueError, RecursionError) as error:
        db.rollback()
        detail = str(error) if not isinstance(error, (json.JSONDecodeError, RecursionError)) else "Проверьте формат JSON."
        raise HTTPException(400, detail) from None
    return RedirectResponse("/admin", 303)


@router.post("/{kind}/delete/{item_id}")
async def delete_item(kind: str, item_id: int, request: Request, user=Depends(admin), db=Depends(database)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    begin_write(db)
    item = db.get(model_for(kind), item_id, with_for_update=True)
    if not item:
        raise HTTPException(404)
    if kind == "components":
        if any(item_id in b.components_json for b in db.scalars(select(ReadyBuild))):
            raise HTTPException(409, "Комплектующее входит в готовую сборку. Сначала измените её состав.")
        if db.scalar(select(Reservation.order_id).where(Reservation.component_id == item_id).limit(1)):
            raise HTTPException(409, "Комплектующее находится в резерве.")
        if db.scalar(select(ExternalProduct.external_id).where(ExternalProduct.component_id == item_id)):
            raise HTTPException(409, "Комплектующее связано с выгрузкой 1С.")
    db.delete(item)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Товар связан с другими записями магазина.") from None
    return RedirectResponse("/admin", 303)


@router.get("/sync/test-export")
def sync_export(user=Depends(admin), db=Depends(database)):
    if live_mode() or exchange.mode() != "file":
        raise HTTPException(404)
    return JSONResponse(exchange.test_export(db), headers={
        "Content-Disposition": 'attachment; filename="pc-test-catalog.json"',
    })


@router.post("/sync")
async def sync(request: Request, user=Depends(admin), db=Depends(database)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    if exchange.mode() == "off" or form.get("confirm") != "yes":
        raise HTTPException(403, "Обмен отключён или запуск не подтверждён.")
    rate_limit(("sync", user.id), 5, 60)
    from starlette.concurrency import run_in_threadpool
    if not sync_lock.acquire(blocking=False):
        raise HTTPException(409, "Синхронизация уже выполняется.")
    try:
        await run_in_threadpool(exchange.run, db, user.username)
    finally:
        sync_lock.release()
    return RedirectResponse("/admin#sync", 303)


def store_order(db, order_id, lock=False):
    order = db.get(Order, order_id, with_for_update=lock)
    if order is None:
        raise HTTPException(404)
    return order


@router.get("/orders/{order_id}")
def order_page(order_id: int, request: Request, before: int = 0, user=Depends(admin), db=Depends(database)):
    order = store_order(db, order_id)
    history = list(db.scalars(select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.id.desc())))
    return render(request, "order.html", staff=True, history=history, **chat_view(db, order, before),
                  statuses=TRANSITIONS.get(order.status, ()), payments=PAYMENT_TRANSITIONS.get(order.payment_status, ()))


@router.get("/orders/{order_id}/state")
def state(order_id: int, request: Request, user=Depends(admin), db=Depends(database)):
    return chat_state(db, store_order(db, order_id))


@router.post("/orders/{order_id}/{action}")
async def update_order(order_id: int, action: str, request: Request, background: BackgroundTasks,
                       user=Depends(admin), db=Depends(database)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    if action == "messages":
        post_message(db, store_order(db, order_id), True, user.username, form.get("message"))
        return RedirectResponse(f"/admin/orders/{order_id}#chat", 303)
    if action == "read":
        mark_read(db, store_order(db, order_id), True, str(form.get("latest", "")))
        return {"ok": True}
    if action not in ("status", "payment"):
        raise HTTPException(404)
    comment = str(form.get("comment", "")).strip()
    if not 1 <= len(comment) <= 1000:
        raise HTTPException(400, "Добавьте комментарий от 1 до 1000 символов.")
    author = user.username
    expired = expire(db)
    db.rollback()
    begin_write(db)
    order = store_order(db, order_id, lock=True)
    value = str(form.get(action, ""))
    if action == "status":
        if value == CANCELED and form.get("confirm") != "yes":
            raise HTTPException(400, "Подтвердите отмену заказа.")
        change_status(db, order, value, author, comment)
    else:
        change_payment(db, order, value, form.get("amount"), author, comment)
    db.commit()
    for expired_id in expired:
        background.add_task(notify_order, expired_id, CANCELED)
    background.add_task(notify_order, order_id, value)
    return RedirectResponse(f"/admin/orders/{order_id}", 303)
