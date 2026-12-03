import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from .admin import router as admin_router
from .buyer import router as buyer_router
from .catalog import FIELDS, compatibility, quote_revision, selection, snapshot
from .database import ROOT, SessionLocal
from .migrations import remove_default_access, upgrade
from .models import Category, Component, ReadyBuild
from .notify import live_mode, notify_order
from .orders import create, expire, CANCELED
from .security import check_csrf, client_key, rate_limit
from .web import database, expire_and_notify, json_body, render

secret = os.getenv("SECRET_KEY", "")
if len(secret) < 32:
    raise RuntimeError("Создайте .env: SECRET_KEY должен содержать минимум 32 символа.")
if os.getenv("APP_MODE", "development") not in ("development", "production"):
    raise RuntimeError("APP_MODE должен быть development или production.")
if live_mode() and os.getenv("COOKIE_SECURE") != "true":
    raise RuntimeError("Для APP_MODE=production включите COOKIE_SECURE=true и HTTPS.")


def startup():
    upgrade()
    with SessionLocal() as db:
        remove_default_access(db)


async def reservation_worker():
    while True:
        try:
            await run_in_threadpool(expire_and_notify)
        except Exception:
            logging.getLogger("pc.reserve").error("Не удалось обработать истёкшие резервы.")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app):
    await run_in_threadpool(startup)
    task = asyncio.create_task(reservation_worker())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="NEON / PC", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=secret, same_site="lax",
                   https_only=os.getenv("COOKIE_SECURE") == "true", max_age=14400)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
app.mount("/models", StaticFiles(directory=ROOT / "frontend" / "assets" / "models"), name="models")
app.include_router(admin_router)
app.include_router(buyer_router)


@app.middleware("http")
async def headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; connect-src 'self' blob:; img-src 'self' https: data: blob:; "
        "style-src 'self' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; "
        "script-src 'self' 'wasm-unsafe-eval'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    if not request.url.path.startswith(("/static/", "/models/")):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(HTTPException)
async def friendly_error(request, exc):
    from fastapi.exception_handlers import http_exception_handler
    if request.url.path.startswith("/api/") or exc.status_code == 303:
        return await http_exception_handler(request, exc)
    response = render(request, "error.html", status_code=exc.status_code, detail={
        404: "Страница не найдена или недоступна в этой сессии.",
        400: "Проверьте введённые данные.",
    }.get(exc.status_code, "Не удалось выполнить запрос.") if not isinstance(exc.detail, str)
        or exc.detail == "Not Found" else exc.detail)
    response.headers.update(exc.headers or {})
    return response


def visible(query, model):
    return query.where(model.demo.is_(False)) if live_mode() else query


def storefront_builds(db):
    parts = {item.id: item for item in db.scalars(select(Component))}
    builds, availability = [], {}
    for build in db.scalars(visible(select(ReadyBuild), ReadyBuild)):
        items = [parts.get(item_id) for item_id in build.components_json]
        if live_mode() and any(item and item.demo for item in items):
            continue
        builds.append(build)
        availability[build.id] = bool(items) and all(item and item.stock_quantity > 0 for item in items)
    return {"builds": builds, "availability": availability}


@app.get("/")
def landing(request: Request, db=Depends(database)):
    return render(request, "index.html", **storefront_builds(db))


@app.get("/builds")
def builds_page(request: Request, db=Depends(database)):
    return render(request, "builds.html", **storefront_builds(db))


@app.get("/configurator")
def configurator(request: Request):
    return render(request, "configurator.html")


@app.get("/privacy")
def privacy(request: Request):
    return render(request, "privacy.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return RedirectResponse("/static/favicon.svg", 308)


@app.get("/catalog")
def catalog_page(request: Request, category: int = 0, q: str = "", in_stock: bool = False, db=Depends(database)):
    categories = list(db.scalars(select(Category).order_by(Category.id)))
    query = visible(select(Component).order_by(Component.name), Component)
    if category:
        query = query.where(Component.category_id == category)
    if in_stock:
        query = query.where(Component.stock_quantity > 0)
    terms = q[:100].casefold().split()
    items = []
    for item in db.scalars(query):
        search_fields = f"{item.name} {item.specs_json}".casefold()
        if all(term in search_fields for term in terms):
            items.append(item)
    return render(request, "catalog.html", categories=categories, items=items, selected=category,
                  q=q[:100], in_stock=in_stock)


@app.get("/catalog/{item_id}")
def product_page(item_id: int, request: Request, db=Depends(database)):
    item = db.get(Component, item_id)
    if item is None or (live_mode() and item.demo):
        raise HTTPException(404)
    return render(request, "product.html", item=item, category=db.get(Category, item.category_id))


@app.get("/compare")
def compare(request: Request, category: int = 0, left: int = 0, right: int = 0, db=Depends(database)):
    categories = list(db.scalars(select(Category).order_by(Category.id)))
    chosen = next((c for c in categories if c.id == category), None)
    chosen = chosen or next((c for c in categories if c.name == "Видеокарта"), None)
    items = list(db.scalars(visible(select(Component).where(Component.category_id == chosen.id)
                                   .order_by(Component.name), Component))) if chosen else []
    by_id = {c.id: c for c in items}
    pair = [by_id[left], by_id[right]] if left in by_id and right in by_id and left != right else []
    fields = dict.fromkeys((*FIELDS.get(chosen.name if chosen else "", ()),
                            *(k for item in pair for k in item.specs_json)))
    return render(request, "compare.html", categories=categories, chosen=chosen, items=items, pair=pair,
                  fields=fields, left=left, right=right)


@app.get("/api/catalog")
def catalog(db=Depends(database)):
    names = {"Процессор": "cpu", "Материнская плата": "motherboard", "ОЗУ": "ram",
             "Видеокарта": "gpu", "Накопитель": "storage"}
    categories = list(db.scalars(select(Category).order_by(Category.id)))
    models = {c.id: names.get(c.name) for c in categories}
    parts = []
    for component in db.scalars(visible(select(Component).order_by(Component.id), Component)):
        name = models.get(component.category_id)
        model = f"/models/{name}.glb" if name and (ROOT / "frontend/assets/models" / f"{name}.glb").is_file() else None
        parts.append({"id": component.id, "category_id": component.category_id, "name": component.name,
                      "specs_json": component.specs_json, "price": str(component.price),
                      "stock_quantity": component.stock_quantity, "image_url": component.image_url,
                      "model_url": model, "demo": component.demo, "needs_review": component.needs_review})
    return {"categories": [{"id": c.id, "name": c.name} for c in categories], "components": parts}


@app.post("/api/quote")
def quote(request: Request, data=Depends(json_body), db=Depends(database)):
    check_csrf(request, request.headers.get("X-CSRF-Token"))
    rate_limit(("quote", client_key(request)), 180, 60)
    build, items, amount = selection(db, data)
    if live_mode() and ((build and build.demo) or any(item.demo for item in items)):
        raise HTTPException(404)
    return {"components": snapshot(items), "total_price": str(amount), "name": build.name if build else None,
            "revision": quote_revision(build, items, amount),
            "demo": bool(build and build.demo) or any(i.demo for i in items),
            "needs_review": bool(build and build.needs_review) or any(i.needs_review for i in items),
            "out_of_stock": [i.name for i in items if i.stock_quantity < 1], **compatibility(db, items)}


@app.post("/api/orders", status_code=201)
def create_order(request: Request, background: BackgroundTasks, data=Depends(json_body), db=Depends(database)):
    check_csrf(request, request.headers.get("X-CSRF-Token"))
    rate_limit(("create", client_key(request)), 12, 600)
    expired = expire(db)
    db.rollback()
    order, code, created = create(db, data, request.session, allow_demo=not live_mode())
    for order_id in expired:
        background.add_task(notify_order, order_id, CANCELED)
    if created:
        background.add_task(notify_order, order.id, "Новый заказ")
    return {"id": order.id, "url": f"/orders/{order.id}", "recovery_code": code,
            "message": "Заказ оформлен.", "total_price": str(order.total_price)}

