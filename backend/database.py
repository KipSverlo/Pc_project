import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
url = make_url(os.getenv("DATABASE_URL") or f"sqlite:///{ROOT / 'store.db'}")
sqlite = url.get_backend_name() == "sqlite"
engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 20} if sqlite else {})

if sqlite:
    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")


SessionLocal = sessionmaker(engine)


class Base(DeclarativeBase):
    pass


def begin_write(db):
    if sqlite:
        db.execute(text("BEGIN IMMEDIATE"))

