from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, Integer, JSON, Numeric, String, Text, false, true

from .database import Base


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String(80), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False)


class Category(Base):
    __tablename__ = "categories"
    id = Column(Integer, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)


class Component(Base):
    __tablename__ = "components"
    __table_args__ = (CheckConstraint("price >= 0"), CheckConstraint("stock_quantity >= 0"))
    id = Column(Integer, primary_key=True)
    category_id = Column(Integer, ForeignKey("categories.id"), nullable=False)
    name = Column(String(200), nullable=False)
    specs_json = Column(JSON, nullable=False, default=dict)
    price = Column(Numeric(12, 2), nullable=False)
    stock_quantity = Column(Integer, nullable=False, default=0)
    image_url = Column(String(1000), default="")
    description = Column(Text, nullable=False, default="", server_default="")
    demo = Column(Boolean, nullable=False, default=False, server_default=false())
    needs_review = Column(Boolean, nullable=False, default=True, server_default=true())
    benchmarks = Column(JSON, nullable=False, default=list, server_default="[]")


class ReadyBuild(Base):
    __tablename__ = "ready_builds"
    __table_args__ = (CheckConstraint("price >= 0"),)
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, default="")
    price = Column(Numeric(12, 2), nullable=False)
    image_url = Column(String(1000), default="")
    components_json = Column(JSON, nullable=False, default=list)
    demo = Column(Boolean, nullable=False, default=False, server_default=false())
    needs_review = Column(Boolean, nullable=False, default=True, server_default=true())


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True)
    customer_name = Column(String(100), nullable=False)
    phone = Column(String(30), nullable=False)
    telegram = Column(String(32))
    type = Column(String(10), nullable=False)
    details_json = Column(JSON, nullable=False)
    total_price = Column(Numeric(12, 2), nullable=False)
    status = Column(String(40), nullable=False, default="Новый")
    payment_status = Column(String(40), nullable=False, default="Не оплачено", server_default="Не оплачено")
    paid_amount = Column(Numeric(12, 2), nullable=False, default=0, server_default="0")
    reserve_until = Column(DateTime)
    recovery_until = Column(DateTime)
    checkout_ref = Column(String(64), unique=True)
    recovery_hash = Column(String(64), unique=True)
    browser_hash = Column(String(64), index=True)
    verified_phone = Column(String(16), index=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Reservation(Base):
    __tablename__ = "reservations"
    order_id = Column(Integer, ForeignKey("orders.id"), primary_key=True)
    component_id = Column(Integer, ForeignKey("components.id"), primary_key=True, index=True)
    quantity = Column(Integer, nullable=False, default=1)
    __table_args__ = (CheckConstraint("quantity > 0"),)


class OrderEvent(Base):
    __tablename__ = "order_events"
    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False, index=True)
    kind = Column(String(20), nullable=False)
    old_value = Column(String(80))
    new_value = Column(String(80), nullable=False)
    author = Column(String(100), nullable=False)
    comment = Column(Text, nullable=False, default="")
    amount = Column(Numeric(12, 2))
    created_at = Column(DateTime, nullable=False, default=utcnow)


class Message(Base):
    __tablename__ = "order_messages"
    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False, index=True)
    staff = Column(Boolean, nullable=False)
    author = Column(String(100), nullable=False)
    text = Column(Text, nullable=False)
    read_at = Column(DateTime)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class SmsChallenge(Base):
    __tablename__ = "sms_challenges"
    id = Column(String(32), primary_key=True)
    phone = Column(String(16), nullable=False)
    digest = Column(String(64), nullable=False)
    expires = Column(DateTime, nullable=False, index=True)
    attempts = Column(Integer, nullable=False, default=0)


class ExternalProduct(Base):
    __tablename__ = "external_products"
    source = Column(String(20), primary_key=True)
    external_id = Column(String(150), primary_key=True)
    component_id = Column(Integer, ForeignKey("components.id"), nullable=False, unique=True)


class SyncRun(Base):
    __tablename__ = "sync_runs"
    id = Column(Integer, primary_key=True)
    mode = Column(String(30), nullable=False)
    author = Column(String(80), nullable=False)
    result = Column(String(30), nullable=False)
    count = Column(Integer, nullable=False, default=0)
    errors = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime, nullable=False, default=utcnow)

