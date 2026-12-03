import json
import os
import re
import secrets
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import AsyncMock, patch
from sqlalchemy import create_engine, select

# Отдельная база: проверки не затрагивают рабочие заявки и остатки.
sandbox = tempfile.TemporaryDirectory(prefix="pc-store-tests-", dir=Path(__file__).resolve().parent)
os.environ["DATABASE_URL"] = "sqlite:///" + str(Path(sandbox.name) / "test.db")
os.environ["SECRET_KEY"] = secrets.token_urlsafe(48)
os.environ["APP_MODE"] = "development"
os.environ["COOKIE_SECURE"] = "false"
os.environ["ONEC_MODE"] = "off"
os.environ["ADMIN_USERNAME"] = "test-operator"
os.environ["ADMIN_PASSWORD"] = secrets.token_urlsafe(20)
from fastapi.testclient import TestClient
from backend.main import app
from backend import migrations
from backend.orders import CANCELED, WORK, ASSEMBLY, READY, DEPOSIT, PAID, expire
from backend.security import _buckets
from backend.database import Base, engine, SessionLocal
from backend.models import Component, ExternalProduct, Order, OrderEvent, ReadyBuild, SmsChallenge, SyncRun, utcnow
from seed import create_admin, seed

def tearDownModule():
    engine.dispose()
    sandbox.cleanup()

class StoreTests(unittest.TestCase):
    def tearDown(self):
        self.client.close()

    def setUp(self):
        Base.metadata.drop_all(engine)
        seed()
        create_admin(os.environ["ADMIN_USERNAME"], os.environ["ADMIN_PASSWORD"])
        _buckets.clear()
        self.client = TestClient(app)
        page = self.client.get("/")
        self.csrf = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
        self.headers = {"X-CSRF-Token": self.csrf}

    def order(self, ids, **extra):
        return self.client.post("/api/orders", headers=self.headers, json={
            "type": "config", "component_ids": ids, "customer_name": "Тестовый клиент",
            "phone": "+7 (000) 000-00-00", "consent": True, **extra})

    def login(self):
        response = self.client.post("/admin/login", data={"csrf": self.csrf,
            "username": os.environ["ADMIN_USERNAME"], "password": os.environ["ADMIN_PASSWORD"]})
        self.assertEqual(response.status_code, 200)
        self.csrf = re.search(r'name="csrf-token" content="([^"]+)"', response.text).group(1)

    def test_pages_and_access(self):
        for path in ("/", "/builds", "/configurator", "/privacy", "/favicon.ico",
                     "/admin/login", "/api/catalog", "/static/style.css", "/static/app.js"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertEqual(self.client.get("/admin", follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.post("/api/orders", json={}).status_code, 403)
        self.assertEqual(self.client.post("/admin/components/save", data={},
                                        follow_redirects=False).status_code, 303)

    def test_compatibility_and_price(self):
        self.assertEqual(self.order([1, 4]).status_code, 400)
        self.assertEqual(self.order([1, 3, 6]).status_code, 400)
        self.assertEqual(self.order([1, 2]).status_code, 400)
        self.assertEqual(self.order([999]).status_code, 400)
        result = self.order([1, 3, 5], total_price=1)
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json()["total_price"], "46970.00")
        with SessionLocal() as db:
            self.assertEqual(db.get(Component, 1).stock_quantity, 9)
            self.assertEqual(db.get(Order, result.json()["id"]).details_json["components"][0]["name"], "Intel Core i5-13400F")

    def test_stock_rollback(self):
        with SessionLocal() as db:
            db.get(Component, 3).stock_quantity = 0
            db.commit()
        self.assertEqual(self.order([1, 3]).status_code, 409)
        with SessionLocal() as db:
            self.assertEqual(db.get(Component, 1).stock_quantity, 10)

    def test_ready_order_and_status(self):
        response = self.order([], type="ready", build_id=1)
        self.assertEqual(response.status_code, 201, response.text)
        order_id = response.json()["id"]
        self.assertEqual(response.json()["total_price"], "99900.00")
        self.login()
        for status in (WORK, ASSEMBLY, READY):
            response = self.client.post(f"/admin/orders/{order_id}/status",
                data={"csrf": self.csrf, "status": status, "comment": "Обработано"})
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.post(f"/admin/orders/{order_id}/status",
            data={"csrf": self.csrf, "status": "Новый", "comment": "Проверка"}).status_code, 400)

    def test_admin_crud_validation(self):
        self.login()
        for kind in ("components", "builds"):
            self.assertEqual(self.client.get(f"/admin/{kind}/edit/0").status_code, 200)
            self.assertEqual(self.client.get(f"/admin/{kind}/edit/1").status_code, 200)
        payload = {"csrf": self.csrf, "id": 0, "name": "Тестовый SSD", "price": "1200.50",
                   "image_url": "", "category_id": 5, "stock_quantity": 2, "specs_json": "{}"}
        response = self.client.post("/admin/components/save", data=payload)
        self.assertEqual(response.status_code, 200, response.text)
        with SessionLocal() as db:
            item = db.query(Component).filter_by(name="Тестовый SSD").one()
            item_id = item.id
        payload.update(id=item_id, price="1300.50")
        self.assertEqual(self.client.post("/admin/components/save", data=payload).status_code, 200)
        payload["specs_json"] = "broken json"
        self.assertEqual(self.client.post("/admin/components/save", data=payload).status_code, 400)
        self.assertEqual(self.client.post(f"/admin/components/delete/{item_id}", data={"csrf": self.csrf}).status_code, 200)
        self.assertEqual(self.client.post("/admin/components/delete/1", data={"csrf": self.csrf}).status_code, 409)
        ready = {"csrf": self.csrf, "id": 0, "name": "Тест", "price": "50000", "description": "Тест",
                 "image_url": "", "components_json": "[1,3,5]"}
        self.assertEqual(self.client.post("/admin/builds/save", data=ready).status_code, 200)
        with SessionLocal() as db:
            build_id = db.query(ReadyBuild).filter_by(name="Тест").one().id
        ready.update(id=build_id, name="Обновлено")
        self.assertEqual(self.client.post("/admin/builds/save", data=ready).status_code, 200)
        self.assertEqual(self.client.post(f"/admin/builds/delete/{build_id}", data={"csrf": self.csrf}).status_code, 200)

    def test_consent_and_public_texts(self):
        without = self.order([1], consent=False)
        self.assertEqual(without.status_code, 400)
        self.assertIn("согласия", without.json()["detail"])
        privacy = self.client.get("/privacy")
        self.assertIn("Политика конфиденциальности", privacy.text)
        self.assertIn("152-ФЗ", privacy.text)
        home = self.client.get("/")
        self.assertIn("Доставка, оплата и гарантия", home.text)
        self.assertIn("политикой конфиденциальности", home.text)
        self.assertNotIn("undefined", home.text)

    def test_seed_repeat_and_input(self):
        seed()
        with SessionLocal() as db:
            self.assertEqual(db.query(Component).count(), 43)
        self.assertEqual(self.order([1], phone="не телефон").status_code, 400)
        self.assertEqual(self.order([1,1]).status_code, 400)
        self.assertEqual(self.order([True]).status_code, 400)

    def test_quote_and_extended_compatibility(self):
        ids = [1, 3, 5, 7, 8, 9, 10, 12]
        with SessionLocal() as db:
            for item_id, changes in (
                (3, {"ram_slots": 1, "storage_ports": {"SATA": 2}}),
                (9, {"power": 200, "connectors": {"ATX24": 1}}),
                (10, {"max_gpu_mm": 100, "board_formats": ["ITX"]}),
            ):
                item = db.get(Component, item_id)
                item.specs_json = {**item.specs_json, **changes}
            db.commit()
        result = self.client.post("/api/quote", headers=self.headers,
                                  json={"type": "config", "component_ids": ids}).json()
        self.assertEqual(len(result["errors"]), 6, result)
        self.assertIn("BIOS", " ".join(result["checks"]))
        self.assertEqual(result["estimated_psu_w"], 404)
        self.assertEqual(self.order(ids).status_code, 400)
        self.assertEqual(self.order([1], expected_total="1").status_code, 409)
        self.assertEqual(self.order([1], quote_revision="old").status_code, 409)
        self.assertIn("Данные не добавлены", self.client.get("/compare?left=7&right=11").text)

    def test_recovery_scope_chat_and_xss(self):
        result = self.order([1]).json()
        path = result["url"]
        message = "<script>alert('chat')</script>"
        self.assertEqual(self.client.post(path + "/messages",
                         data={"csrf": self.csrf, "message": message}).status_code, 200)
        self.assertIn("&lt;script&gt;", self.client.get(path).text)
        with TestClient(app) as other:
            page = other.get("/orders")
            csrf = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
            self.assertEqual(other.get(path).status_code, 404)
            self.assertEqual(other.get(path + "/state").status_code, 404)
            self.assertEqual(other.post(path + "/messages", data={"csrf": csrf, "message": "x"}).status_code, 404)
            response = other.post("/orders/recover", data={"csrf": csrf, "code": result["recovery_code"]})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(other.post("/orders/recover", data={
                "csrf": csrf, "code": result["recovery_code"]}).status_code, 400)
            self.assertEqual(self.client.get(path).status_code, 404)
            self.login()
            self.assertIn("Новых: 1", self.client.get("/admin").text)
            staff_path = "/admin" + path
            self.assertEqual(self.client.post(staff_path + "/messages", data={
                "csrf": self.csrf, "message": "Ответ менеджера"}).status_code, 200)
            self.assertIn("Новых сообщений: 1", other.get("/orders").text)
            self.assertIn("Ответ менеджера", other.get(path).text)

    def test_payment_and_reservation_lifetime(self):
        first = self.order([1]).json()["id"]
        second = self.order([3]).json()["id"]
        with SessionLocal() as db:
            db.get(Order, first).reserve_until = utcnow() - timedelta(seconds=1)
            db.commit()
            self.assertEqual(expire(db), [first])
            self.assertEqual(expire(db), [])
            self.assertEqual(db.get(Component, 1).stock_quantity, 10)
            self.assertEqual(db.get(Order, first).status, CANCELED)
        self.login()
        path = f"/admin/orders/{second}"
        form = {"csrf": self.csrf, "comment": "Отметка по выписке"}
        self.assertEqual(self.client.post(path + "/payment", data={**form, "payment": PAID, "amount": "1"}).status_code, 400)
        self.assertEqual(self.client.post(path + "/payment", data={
            **form, "payment": DEPOSIT, "amount": "1000"}).status_code, 200)
        self.assertEqual(self.client.post(path + "/status", data={**form, "status": CANCELED}).status_code, 400)
        self.assertEqual(self.client.post(path + "/status", data={
            **form, "status": CANCELED, "confirm": "yes"}).status_code, 200)
        with SessionLocal() as db:
            self.assertEqual(db.get(Component, 3).stock_quantity, 10)
            order = db.get(Order, second)
            self.assertEqual(order.payment_status, DEPOSIT)
            self.assertEqual(order.status, CANCELED)
            self.assertEqual(len(db.scalars(select(OrderEvent).where(OrderEvent.order_id == second)).all()), 4)

    def test_last_unit_and_retry(self):
        with SessionLocal() as db:
            db.get(Component, 1).stock_quantity = 1
            db.commit()

        def request_order():
            with TestClient(app) as user:
                token = re.search(r'name="csrf-token" content="([^"]+)"', user.get("/").text).group(1)
                return user.post("/api/orders", headers={"X-CSRF-Token": token}, json={
                    "type": "config", "component_ids": [1], "customer_name": "Тест",
                    "phone": "+70000000000", "consent": True}).status_code

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(lambda _: request_order(), range(2))), [201, 409])
        ref = "ef2cce87-b41b-4dba-860c-a12e58adba6b"
        first = self.order([2], request_id=ref)
        second = self.order([2], request_id=ref)
        self.assertEqual(first.json(), second.json())
        with SessionLocal() as db:
            self.assertEqual(db.get(Component, 2).stock_quantity, 9)

    def test_phone_verification_and_one_time_challenge(self):
        result = self.order([1]).json()
        data = {"csrf": self.csrf, "phone": "+70000000000"}
        with patch("backend.sms.provider", return_value=None):
            self.assertEqual(self.client.post("/orders/phone/send", data=data).status_code, 503)
        adapter = AsyncMock()
        with patch("backend.sms.provider", return_value=adapter):
            self.assertEqual(self.client.post("/orders/phone/send", data=data).status_code, 200)
            code = adapter.send_code.await_args.args[1]
            wrong = "000000" if code != "000000" else "000001"
            self.assertEqual(self.client.post("/orders/phone/verify", data={
                "csrf": self.csrf, "code": wrong}).status_code, 400)
            self.assertEqual(self.client.post("/orders/phone/verify", data={
                "csrf": self.csrf, "code": code}).status_code, 200)
            self.assertEqual(self.client.post("/orders/phone/verify", data={
                "csrf": self.csrf, "code": code}).status_code, 400)
        with SessionLocal() as db:
            self.assertEqual(db.get(Order, result["id"]).verified_phone, "+70000000000")
            self.assertIsNone(db.scalar(select(SmsChallenge)))

    def test_admin_stale_stock_form_keeps_reservation(self):
        self.login()
        self.assertEqual(self.order([1]).status_code, 403)
        self.headers = {"X-CSRF-Token": self.csrf}
        self.assertEqual(self.order([1]).status_code, 201)
        data = {"csrf": self.csrf, "id": 1, "name": "Товар", "price": "1000.50",
                "category_id": 1, "stock_quantity": 10, "expected_stock": 10, "specs_json": "{}"}
        self.assertEqual(self.client.post("/admin/components/save", data=data).status_code, 409)
        with SessionLocal() as db:
            self.assertEqual(db.get(Component, 1).stock_quantity, 9)

    def test_new_catalog_parts_search_and_complete_build(self):
        names = ["AMD Ryzen 5 5600", "B550 mATX · DDR4", "DDR4-3200 · 32 ГБ (2×16)",
                 "Radeon RX 6600 · 8 ГБ", "SSD NVMe PCIe 4.0 · 2 ТБ", "БП 550 Вт · ATX Bronze",
                 "Корпус Compact Mesh mATX", "Кулер двухбашенный · 2×120 мм"]
        with SessionLocal() as db:
            parts = {item.name: item for item in db.scalars(select(Component))}
            ids = [parts[name].id for name in names]
            self.assertTrue(all(parts[name].demo for name in names))
        quote = self.client.post("/api/quote", headers=self.headers,
                                 json={"type": "config", "component_ids": ids}).json()
        self.assertEqual(quote["errors"], [])
        self.assertEqual(quote["estimated_psu_w"], 350)
        self.assertEqual(self.order(ids, quote_revision=quote["revision"]).status_code, 201)
        seed()
        with SessionLocal() as db:
            self.assertEqual(db.get(Component, ids[0]).stock_quantity, 9)
            db.get(Component, ids[0]).stock_quantity = 0
            db.commit()
        basic = self.client.get("/catalog", params={"q": "AM4 DDR4", "category": 1})
        self.assertIn(names[0], basic.text)
        self.assertNotIn("AMD Ryzen 7 7700", basic.text)
        filtered = self.client.get("/catalog", params={"q": "AM4 DDR4", "category": 1, "in_stock": "true"})
        self.assertNotIn(names[0], filtered.text)
        photo = self.client.get("/static/images/pc-build-example.jpg")
        self.assertEqual(photo.headers["content-type"], "image/jpeg")
        self.assertTrue(photo.content.startswith(bytes.fromhex("ffd8ff")))
        self.assertIn("Фото-пример готового ПК", self.client.get("/builds").text)

    def test_local_file_exchange_round_trip_and_reservation(self):
        self.login()
        form = {"csrf": self.csrf, "confirm": "yes"}
        source = Path(__file__).resolve().parent.parent / "docs" / "onec-example.json"
        self.assertEqual(self.client.get("/admin/sync/test-export").status_code, 404)
        with patch.dict(os.environ, {"APP_MODE": "development", "ONEC_MODE": "file", "ONEC_FILE": str(source)}):
            self.assertEqual(self.client.post("/admin/sync", data=form).status_code, 200)
            with SessionLocal() as db:
                mapping = db.get(ExternalProduct, ("1c-file", "PC-TRAINING-SATA-001"))
                item_id = mapping.component_id
                self.assertTrue(db.get(Component, item_id).demo)
            self.headers = {"X-CSRF-Token": self.csrf}
            self.assertEqual(self.order([item_id]).status_code, 201)
            exported = self.client.get("/admin/sync/test-export")
            self.assertEqual(exported.status_code, 200)
            self.assertIn("attachment", exported.headers["content-disposition"])
            original = json.loads(source.read_text(encoding="utf-8"))
            self.assertEqual(exported.json()["version"], original["version"])
            self.assertCountEqual(exported.json()["products"], original["products"])
            copy = Path(sandbox.name) / "outbound.json"
            copy.write_bytes(exported.content)
            with patch.dict(os.environ, {"ONEC_FILE": str(copy)}):
                self.assertEqual(self.client.post("/admin/sync", data=form).status_code, 200)
            with SessionLocal() as db:
                self.assertEqual(db.get(Component, item_id).stock_quantity, 7)
                self.assertEqual(len(db.scalars(select(ExternalProduct)).all()), 2)

    def test_sync_stub_and_rollback(self):
        self.login()
        form = {"csrf": self.csrf, "confirm": "yes"}
        self.assertEqual(self.client.post("/admin/sync", data=form).status_code, 403)
        with patch.dict(os.environ, {"ONEC_MODE": "stub"}):
            self.assertEqual(self.client.post("/admin/sync", data=form).status_code, 200)
            self.assertEqual(self.client.post("/admin/sync", data=form).status_code, 200)
            invalid = {"version": 1, "products": [{"external_id": ""}]}
            with patch("backend.exchange.fetch_products", return_value=invalid):
                self.assertEqual(self.client.post("/admin/sync", data=form).status_code, 200)
        with SessionLocal() as db:
            self.assertEqual(len(db.scalars(select(ExternalProduct)).all()), 1)
            runs = db.scalars(select(SyncRun).order_by(SyncRun.id)).all()
            self.assertEqual([run.count for run in runs], [1, 1, 0])
            self.assertIn("Строка 1", runs[-1].errors[0])

    def test_upgrade_original_schema_preserves_records(self):
        legacy = create_engine("sqlite://")
        with legacy.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE components (id INTEGER PRIMARY KEY, category_id INTEGER, name TEXT, "
                                 "specs_json JSON, price NUMERIC, stock_quantity INTEGER, image_url TEXT)")
            conn.exec_driver_sql("CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_name TEXT, phone TEXT, "
                                 "type TEXT, details_json JSON, total_price NUMERIC, status TEXT, created_at DATETIME)")
            conn.exec_driver_sql("INSERT INTO components VALUES (42, 1, 'old', '{}', 420, 7, NULL)")
            conn.exec_driver_sql("INSERT INTO orders VALUES (100, 'old', '+70000000000', 'config', '{}', "
                                 "420, 'Выполнен', '2026-01-01 00:00:00')")
        with patch.object(migrations, "engine", legacy):
            migrations.upgrade()
            migrations.upgrade()
        with legacy.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT stock_quantity, demo, needs_review FROM components").one(),
                             (7, 0, 1))
            self.assertEqual(conn.exec_driver_sql("SELECT status, payment_status, reserve_until FROM orders").one(),
                             ("Выполнен", "Не оплачено", None))
        legacy.dispose()


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        engine.dispose()
        sandbox.cleanup()

