import hashlib
import json
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException
from sqlalchemy import select

from .models import Category, Component, ReadyBuild

CATEGORIES = ("Процессор", "Материнская плата", "ОЗУ", "Видеокарта", "Накопитель",
              "Блок питания", "Корпус", "Охлаждение")
LABELS = {
    "socket": "Сокет", "ram_type": "Тип памяти", "ram_slots": "Слоты ОЗУ",
    "modules": "Модулей в комплекте", "capacity": "Ёмкость", "power": "Мощность, Вт",
    "memory": "Видеопамять", "memory_type": "Тип видеопамяти", "length_mm": "Длина, мм",
    "max_gpu_mm": "Макс. длина видеокарты, мм", "form_factor": "Форм-фактор",
    "board_formats": "Поддерживаемые платы", "connectors": "Разъёмы питания",
    "interface": "Интерфейс накопителя", "storage_ports": "Разъёмы накопителей",
    "cores": "Ядра", "threads": "Потоки", "supported_sockets": "Поддерживаемые сокеты",
    "speed_mt_s": "Скорость памяти, МТ/с",
}
FIELDS = {
    CATEGORIES[0]: ("socket", "cores", "threads", "ram_type", "power"),
    CATEGORIES[1]: ("socket", "ram_type", "ram_slots", "form_factor", "storage_ports", "connectors"),
    CATEGORIES[2]: ("ram_type", "capacity", "modules", "speed_mt_s"),
    CATEGORIES[3]: ("memory", "memory_type", "power", "length_mm", "connectors"),
    CATEGORIES[4]: ("interface", "capacity"),
    CATEGORIES[5]: ("power", "connectors"),
    CATEGORIES[6]: ("board_formats", "max_gpu_mm"),
    CATEGORIES[7]: ("supported_sockets", "power"),
}


def price_value(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Укажите цену или сумму в рублях.") from None
    if not amount.is_finite() or not 0 <= amount <= 99999999 or amount.as_tuple().exponent < -2:
        raise ValueError("Укажите сумму от 0 до 99 999 999 ₽ с точностью до копейки.")
    return amount


def selected_components(db, ids, lock=False):
    if not isinstance(ids, list) or not 1 <= len(ids) <= 50 or any(
        type(i) is not int or not 1 <= i <= 2147483647 for i in ids
    ):
        raise HTTPException(400, "Выберите от 1 до 50 комплектующих.")
    if len(ids) != len(set(ids)):
        raise HTTPException(400, "Выберите комплектующие без повторов.")
    query = select(Component).where(Component.id.in_(ids)).order_by(Component.id)
    if lock:
        query = query.with_for_update()
    items = {item.id: item for item in db.scalars(query)}
    if len(items) != len(ids):
        raise HTTPException(400, "Некоторые комплектующие больше не доступны.")
    if len({item.category_id for item in items.values()}) != len(items):
        raise HTTPException(400, "Можно выбрать только один товар из каждой категории. Для ОЗУ выберите комплект модулей.")
    return [items[i] for i in ids]


def compatibility(db, items):
    categories = dict(db.execute(select(Category.id, Category.name)).all())
    parts = {categories[item.category_id]: item.specs_json or {} for item in items}
    cpu, board, ram, gpu, drive, psu, case, cooler = (parts.get(name) for name in CATEGORIES)
    errors, checks = [], []

    def rule(label, left, right, compare, conflict):
        if left is None or right is None:
            checks.append(f"Нужно проверить: {label}. Не хватает данных одной или обеих деталей.")
        elif not compare(left, right):
            errors.append(conflict)

    def strings(specs, key):
        value = specs.get(key)
        values = value if isinstance(value, list) else [value]
        return {v.strip().upper() for v in values if isinstance(v, str) and v.strip()} or None

    def number(specs, key):
        value = specs.get(key)
        return value if type(value) is int and value >= 0 else None

    def counts(specs, key):
        value = specs.get(key)
        if isinstance(value, dict) and all(isinstance(k, str) and type(v) is int and v >= 0 for k, v in value.items()):
            return {k.strip().upper(): v for k, v in value.items()}
        return None

    def overlap(a, b):
        return bool(a & b)

    if cpu is not None and board is not None:
        rule("сокеты процессора и платы", strings(cpu, "socket"), strings(board, "socket"),
             overlap, "Сокеты процессора и материнской платы не совпадают.")
        checks.append("Нужно проверить: список поддерживаемых процессоров и версия BIOS платы.")
    if ram is not None:
        for device, title in ((board, "платы"), (cpu, "процессора")):
            if device is not None:
                rule(f"поддержка типа ОЗУ со стороны {title}", strings(ram, "ram_type"),
                     strings(device, "ram_type"), overlap, f"Тип ОЗУ не поддерживается со стороны {title}.")
        if board is not None:
            rule("количество модулей ОЗУ и слотов платы", number(ram, "modules"), number(board, "ram_slots"),
                 lambda a, b: a <= b, "Модулей памяти больше, чем слотов на плате.")
    if board is not None and case is not None:
        rule("форм-фактор платы и корпуса", strings(board, "form_factor"), strings(case, "board_formats"),
             overlap, "Корпус не поддерживает форм-фактор материнской платы.")
    if gpu is not None and case is not None:
        rule("длина видеокарты и допустимая длина в корпусе", number(gpu, "length_mm"), number(case, "max_gpu_mm"),
             lambda a, b: a <= b, "Видеокарта длиннее допустимого размера корпуса.")
    if drive is not None and board is not None:
        ports = counts(board, "storage_ports")
        rule("интерфейс накопителя и разъёмы платы", strings(drive, "interface"),
             None if ports is None else {k for k, v in ports.items() if v},
             lambda a, b: a <= b, "На материнской плате нет указанного интерфейса накопителя.")
    if cooler is not None and cpu is not None:
        rule("крепление охлаждения и сокет", strings(cpu, "socket"), strings(cooler, "supported_sockets"),
             overlap, "Система охлаждения не поддерживает сокет процессора.")
    estimated = None
    if psu is not None:
        if cpu is None:
            checks.append("Нужно проверить запас блока питания: не выбран процессор.")
        else:
            loads = [number(cpu, "power")]
            if gpu is not None:
                loads.append(number(gpu, "power"))
            estimated = None if None in loads else ((sum(loads) + 60) * 125 + 99) // 100
            rule("мощность процессора или видеокарты и номинал блока питания", estimated, number(psu, "power"),
                 lambda a, b: a <= b, "Номинал блока питания ниже расчётного ориентира с запасом.")
        needed = {}
        for specs in (board, gpu):
            if specs is None:
                continue
            plugs = counts(specs, "connectors")
            if plugs is None:
                needed = None
                break
            for key, value in plugs.items():
                needed[key] = needed.get(key, 0) + value
        if board is not None or gpu is not None:
            rule("разъёмы питания платы, видеокарты и БП", needed, counts(psu, "connectors"),
                 lambda a, b: all(b.get(key, 0) >= qty for key, qty in a.items()),
                 "Блоку питания не хватает указанных разъёмов для платы и видеокарты.")
    missing = [name.lower() for name in (CATEGORIES[0], CATEGORIES[1], CATEGORIES[2], CATEGORIES[4],
                                          CATEGORIES[5], CATEGORIES[6]) if name not in parts]
    if missing:
        checks.append("Нужно проверить комплектность: " + ", ".join(missing) + ".")
    return {"errors": errors, "checks": checks, "estimated_psu_w": estimated}


def selection(db, data, lock=False):
    kind = data.get("type")
    build = None
    if kind == "ready":
        build_id = data.get("build_id")
        if type(build_id) is not int or not 1 <= build_id <= 2147483647:
            raise HTTPException(400, "Выберите сборку.")
        build = db.get(ReadyBuild, build_id, with_for_update=lock)
        if not build:
            raise HTTPException(404, "Сборка не найдена.")
        ids = build.components_json
    elif kind == "config":
        ids = data.get("component_ids")
    else:
        raise HTTPException(400, "Неизвестный тип заказа.")
    items = selected_components(db, ids, lock=lock)
    amount = build.price if build else sum((i.price for i in items), Decimal("0.00"))
    return build, items, amount


def quote_revision(build, items, amount):
    payload = {"build": [build.id, build.name] if build else None, "amount": str(amount),
               "items": snapshot(items)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def snapshot(items):
    return [{"id": i.id, "name": i.name, "price": str(i.price), "quantity": 1,
             "specs": i.specs_json, "demo": i.demo} for i in items]

