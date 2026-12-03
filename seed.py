"""Prepare schema and seed clearly marked fixtures without resetting stock."""

import os

from sqlalchemy import select

from backend.catalog import CATEGORIES
from backend.database import SessionLocal, begin_write
from backend.demo_parts import ADDITIONAL_PARTS
from backend.migrations import upgrade
from backend.models import Category, Component, ReadyBuild, User
from backend.security import passwords

ROWS = [
    (0, "Intel Core i5-13400F", {"socket": "LGA1700", "ram_type": "DDR5", "power": 148},
     {"cores": 10, "threads": 16}, 21990),
    (0, "AMD Ryzen 5 7600", {"socket": "AM5", "ram_type": "DDR5", "power": 65},
     {"cores": 6, "threads": 12}, 23990),
    (1, "B760 DDR5", {"socket": "LGA1700", "ram_type": "DDR5"},
     {"ram_slots": 4, "form_factor": "ATX", "storage_ports": {"M.2 NVMe": 2, "SATA": 4},
      "connectors": {"ATX24": 1, "EPS8": 1}}, 14990),
    (1, "B650 DDR5", {"socket": "AM5", "ram_type": "DDR5"},
     {"ram_slots": 4, "form_factor": "mATX", "storage_ports": {"M.2 NVMe": 2, "SATA": 4},
      "connectors": {"ATX24": 1, "EPS8": 1}}, 16990),
    (2, "Kingston Fury 32 GB DDR5", {"ram_type": "DDR5", "capacity": "32 GB"}, {"modules": 2}, 9990),
    (2, "Kingston Fury 16 GB DDR4", {"ram_type": "DDR4", "capacity": "16 GB"}, {"modules": 2}, 3990),
    (3, "GeForce RTX 4060 8 GB", {"power": 115, "memory": "8 GB"},
     {"memory_type": "GDDR6", "length_mm": 230, "connectors": {"PCIe8": 1}}, 35990),
    (4, "NVMe SSD 1 TB", {"capacity": "1 TB"}, {"interface": "M.2 NVMe"}, 5990),
    (5, "650W Bronze", {"power": 650}, {"connectors": {"ATX24": 1, "EPS8": 1, "PCIe8": 2}}, 5990),
    (6, "Airflow Tower", {"format": "ATX"}, {"board_formats": ["ATX", "mATX"], "max_gpu_mm": 310}, 4990),
    (3, "Radeon RX 7600 8 GB", {"power": 165, "memory": "8 GB"},
     {"memory_type": "GDDR6", "length_mm": 250, "connectors": {"PCIe8": 1}}, 31990),
    (7, "Башенный кулер · 120 мм", {}, {"supported_sockets": ["AM5", "LGA1700"], "power": 150}, 2490),
    (4, "SSD SATA 2,5″ · 500 ГБ", {}, {"interface": "SATA", "capacity": "500 ГБ"}, 3490),
]
ROWS.extend((category, name, {}, specs, price) for category, name, specs, price in ADDITIONAL_PARTS)
DESCRIPTION = "Демонстрационная позиция. Цена, остаток и параметры предназначены для проверки магазина."
LEGACY_BUILD = "Демонстрационная сборка для игр и работы. Intel Core i5 / RTX 4060 / 32 GB DDR5 / SSD 1 TB."


def seed():
    upgrade()
    with SessionLocal() as db:
        begin_write(db)
        cats = {c.name: c for c in db.scalars(select(Category))}
        for name in CATEGORIES:
            if name not in cats:
                cats[name] = Category(name=name)
                db.add(cats[name])
        db.flush()
        matched = []
        for index, (category, name, original, extra, price) in enumerate(ROWS):
            existing = db.scalar(select(Component).where(Component.name == name,
                                                         Component.category_id == cats[CATEGORIES[category]].id))
            if existing is None:
                existing = Component(category_id=cats[CATEGORIES[category]].id, name=name,
                                     specs_json={**original, **extra}, price=price, stock_quantity=10,
                                     demo=True, needs_review=True, description=DESCRIPTION)
                db.add(existing)
            elif (index < 10 and not existing.demo and existing.price == price
                  and existing.specs_json == original and not existing.description and not existing.image_url):
                existing.demo = True
                existing.needs_review = True
                existing.description = DESCRIPTION
                existing.specs_json = {**original, **extra}
            matched.append(existing)
        db.flush()
        build = db.scalar(select(ReadyBuild).where(ReadyBuild.name == "NEON / START"))
        if build is None:
            db.add(ReadyBuild(name="NEON / START", description=LEGACY_BUILD,
                              price=99900, components_json=[matched[i].id for i in (0, 2, 4, 6, 7, 8, 9, 11)],
                              demo=True, needs_review=True))
        elif build.description == LEGACY_BUILD and not build.demo:
            build.demo = True
            build.needs_review = True
        db.commit()
    print("Демоданные готовы. Остатки существующих позиций сохранены.")


def create_admin(username, password, reset=False):
    username = username.strip()
    if not 1 <= len(username) <= 80 or any(c.isspace() or ord(c) < 32 for c in username):
        raise ValueError("Логин должен содержать 1–80 символов без пробелов.")
    if not 12 <= len(password) <= 256 or password.casefold() == username.casefold():
        raise ValueError("Пароль должен содержать 12–256 символов и отличаться от логина.")
    upgrade()
    with SessionLocal() as db:
        begin_write(db)
        user = db.scalar(select(User).where(User.username == username))
        if user and not reset:
            raise ValueError("Логин уже занят. Для смены пароля используйте --reset.")
        if not user:
            user = User(username=username)
            db.add(user)
        user.password_hash = passwords.hash(password)
        db.commit()


if __name__ == "__main__":
    import argparse
    import getpass

    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("demo", "admin", "migrate"), nargs="?", default="demo")
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--interactive", action="store_true",
                        help="Запросить логин и пароль в консоли, пропустив настройки ADMIN_*")
    args = parser.parse_args()
    if args.action == "admin":
        env_username = None if args.interactive else os.getenv("ADMIN_USERNAME")
        env_password = None if args.interactive else os.getenv("ADMIN_PASSWORD")
        username = env_username or input("Логин: ")
        password = env_password or getpass.getpass("Пароль (ввод скрыт): ")
        try:
            create_admin(username, password, reset=args.reset)
        except ValueError as error:
            hint = "\nДля ручного ввода запустите seed.py admin --interactive." if (
                env_username or env_password) else ""
            raise SystemExit(f"{error}{hint}") from None
        print("Учётная запись администратора готова.")
    elif args.action == "migrate":
        upgrade()
        print("Схема актуальна.")
    else:
        seed()

