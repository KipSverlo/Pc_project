"""Create .env without storing the administrator password."""

import secrets
from pathlib import Path

root = Path(__file__).resolve().parent
path = root / ".env"
try:
    with path.open("x", encoding="utf-8") as stream:
        sample = (root / ".env.example").read_text(encoding="utf-8")
        stream.write(sample.replace("SECRET_KEY=\n", f"SECRET_KEY={secrets.token_urlsafe(48)}\n", 1))
    print(".env создан. Для учётной записи выполните: python seed.py admin")
except FileExistsError:
    print(".env уже существует.")

