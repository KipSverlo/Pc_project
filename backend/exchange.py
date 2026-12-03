"""1C exchange boundary. The JSON transport is a proposed gateway contract."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from .catalog import CATEGORIES, price_value
from .database import begin_write
from .models import Category, Component, ExternalProduct, Reservation, SyncRun
from .notify import live_mode


def mode():
    return os.getenv("ONEC_MODE", "off").strip().lower()


def fetch_products(selected_mode):
    if selected_mode == "stub" and not live_mode():
        return {"version": 1, "products": [
            {"external_id": "DEMO-SSD-1", "category": "Накопитель", "name": "Демо 1С · SSD SATA",
             "price": "4990.00", "physical_stock": 12, "specs": {"interface": "SATA", "capacity": "1 ТБ"}}
        ]}
    if selected_mode == "file" and not live_mode():
        return read_test_file()
    if selected_mode != "http" or not live_mode():
        raise ValueError("Обмен отключён или режим недоступен.")
    url = os.getenv("ONEC_URL", "")
    auth = os.getenv("ONEC_AUTH", "none").lower()
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise ValueError("Укажите корректный HTTPS URL шлюза 1С.") from None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Укажите HTTPS URL шлюза 1С без учётных данных.")
    kwargs = {}
    if auth == "bearer" and os.getenv("ONEC_TOKEN"):
        kwargs["headers"] = {"Authorization": f"Bearer {os.environ['ONEC_TOKEN']}"}
    elif auth == "basic" and os.getenv("ONEC_USERNAME") and os.getenv("ONEC_PASSWORD"):
        kwargs["auth"] = (os.environ["ONEC_USERNAME"], os.environ["ONEC_PASSWORD"])
    elif auth != "none":
        raise ValueError("Проверьте ONEC_AUTH и параметры доступа.")
    try:
        timeout = max(1, min(20, int(os.getenv("ONEC_TIMEOUT_SECONDS", "8"))))
    except ValueError:
        raise ValueError("Некорректный ONEC_TIMEOUT_SECONDS.") from None
    try:
        with httpx.stream("GET", url, timeout=timeout, follow_redirects=False, **kwargs) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > 2_000_000:
                    raise ValueError("Ответ 1С больше 2 МБ.")
    except httpx.HTTPError:
        raise ValueError("Шлюз 1С недоступен или отклонил запрос.") from None
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise ValueError("Шлюз 1С вернул некорректный JSON.") from None


def read_test_file():
    value = os.getenv("ONEC_FILE", "").strip()
    if not value or Path(value).suffix.lower() != ".json":
        raise ValueError("Укажите путь к тестовому JSON-файлу в ONEC_FILE.")
    path = Path(value)
    try:
        with path.open("rb") as stream:
            body = stream.read(2_000_001)
    except (OSError, ValueError):
        raise ValueError("Не удалось прочитать тестовый файл обмена.") from None
    if len(body) > 2_000_000:
        raise ValueError("Тестовый файл больше 2 МБ.")
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise ValueError("Некорректный JSON в тестовом файле.") from None


def test_export(db):
    reserved = (select(Reservation.component_id, func.sum(Reservation.quantity).label("qty"))
                .group_by(Reservation.component_id).subquery())
    query = (select(ExternalProduct.external_id, Category.name, Component, func.coalesce(reserved.c.qty, 0))
             .join(Component, Component.id == ExternalProduct.component_id)
             .join(Category, Category.id == Component.category_id)
             .outerjoin(reserved, reserved.c.component_id == Component.id)
             .where(ExternalProduct.source == "1c-file", Component.demo.is_(True))
             .order_by(ExternalProduct.external_id))
    return {"version": 1, "products": [
        {"external_id": ext, "category": category, "name": item.name, "price": str(item.price),
         "physical_stock": item.stock_quantity + held, "specs": item.specs_json}
        for ext, category, item, held in db.execute(query)
    ]}


def validate(payload):
    if not isinstance(payload, dict) or payload.get("version") != 1 or not isinstance(payload.get("products"), list):
        return [], ["Ожидается объект с version=1 и массивом products."]
    if len(payload["products"]) > 5000:
        return [], ["В пакете должно быть не больше 5000 позиций."]
    rows, errors, seen = [], [], set()
    for index, row in enumerate(payload["products"], 1):
        try:
            if not isinstance(row, dict):
                raise ValueError("ожидается объект")
            external_id, category, name = (row.get(k) for k in ("external_id", "category", "name"))
            if not isinstance(external_id, str) or not 1 <= len(external_id.strip()) <= 150:
                raise ValueError("некорректный внешний ID")
            external_id = external_id.strip()
            if external_id in seen:
                raise ValueError("повтор внешнего ID")
            seen.add(external_id)
            if category not in CATEGORIES or not isinstance(name, str) or not 1 <= len(name.strip()) <= 200:
                raise ValueError("проверьте название и категорию")
            stock, specs = row.get("physical_stock"), row.get("specs")
            if type(stock) is not int or not 0 <= stock <= 100000 or (specs is not None and not isinstance(specs, dict)):
                raise ValueError("проверьте физический остаток и характеристики")
            rows.append((external_id, category, name.strip(), price_value(row.get("price")), stock, specs))
        except ValueError as error:
            if len(errors) < 100:
                errors.append(f"Строка {index}: {error}")
    return rows, errors


def run(db, author):
    selected_mode = mode()
    errors = []
    count = 0
    try:
        rows, errors = validate(fetch_products(selected_mode))
        if not errors:
            db.rollback()
            begin_write(db)
            source = {"stub": "1c-stub", "file": "1c-file"}.get(selected_mode, "1c")
            categories = {c.name: c for c in db.scalars(select(Category))}
            for index, (ext, category, name, price, stock, specs) in enumerate(sorted(rows), 1):
                mapping = db.get(ExternalProduct, (source, ext), with_for_update=True)
                if mapping:
                    item = db.get(Component, mapping.component_id, with_for_update=True)
                    reserved = db.scalar(select(func.sum(Reservation.quantity)).where(
                        Reservation.component_id == item.id)) or 0
                    if stock < reserved:
                        raise ValueError(f"Позиция {index}: физический остаток ниже действующего резерва.")
                    item.price, item.stock_quantity = price, stock - reserved
                    if specs is not None and not item.specs_json:
                        item.specs_json = specs
                else:
                    if db.scalar(select(Component.id).where(Component.name == name).limit(1)) is not None:
                        raise ValueError(f"Позиция {index}: имя уже используется. Сначала сопоставьте внешний ID.")
                    if category not in categories:
                        categories[category] = Category(name=category)
                        db.add(categories[category])
                        db.flush()
                    item = Component(name=name, category_id=categories[category].id, price=price,
                                     stock_quantity=stock, specs_json=specs or {},
                                     demo=selected_mode in ("stub", "file"), needs_review=True)
                    db.add(item)
                    db.flush()
                    db.add(ExternalProduct(source=source, external_id=ext, component_id=item.id))
            count = len(rows)
    except ValueError as error:
        db.rollback()
        errors = [str(error)]
    except SQLAlchemyError:
        db.rollback()
        errors = ["Обмен откатился из-за конфликта базы. Повторите запуск."]
    db.add(SyncRun(mode=selected_mode[:30], author=author, result="Ошибка" if errors else "Готово",
                   count=count if not errors else 0, errors=errors))
    db.commit()
