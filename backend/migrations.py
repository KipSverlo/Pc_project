"""Additive upgrade for the original store schema."""

from sqlalchemy import inspect, select, text
from sqlalchemy.schema import CreateColumn

from .catalog import CATEGORIES
from .database import Base, engine, sqlite
from .models import Category, Component, Order, ReadyBuild, User
from .security import passwords


ADDITIONS = {
    Component: ("description", "demo", "needs_review", "benchmarks"),
    ReadyBuild: ("demo", "needs_review"),
    Order: ("telegram", "payment_status", "paid_amount", "reserve_until", "recovery_until",
            "recovery_hash", "browser_hash", "verified_phone", "checkout_ref"),
}


def upgrade():
    with engine.begin() as conn:
        if sqlite:
            conn.execute(text("BEGIN IMMEDIATE"))
        inspector = inspect(conn)
        for model, fields in ADDITIONS.items():
            table = model.__table__
            if not inspector.has_table(table.name):
                continue
            existing = {column["name"] for column in inspector.get_columns(table.name)}
            for field in fields:
                if field not in existing:
                    ddl = CreateColumn(table.c[field]).compile(dialect=conn.dialect)
                    conn.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {ddl}")
            if model is Order:
                conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_recovery ON orders (recovery_hash)")
                conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_checkout ON orders (checkout_ref)")
                for field in ("browser_hash", "verified_phone"):
                    conn.exec_driver_sql(f"CREATE INDEX IF NOT EXISTS ix_orders_{field} ON orders ({field})")
        Base.metadata.create_all(conn)
        table = Category.__table__
        existing = set(conn.scalars(select(table.c.name)))
        categories = [{"name": name} for name in CATEGORIES if name not in existing]
        if categories:
            conn.execute(table.insert(), categories)


def remove_default_access(db):
    user = db.scalar(select(User).where(User.username == "admin"))
    if user and user.password_hash != "!" and passwords.verify("admin", user.password_hash):
        # Lock the credential and invalidate prior signed sessions without deleting the account.
        user.password_hash = "!"
        db.commit()
