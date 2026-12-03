import secrets
import time
from collections import OrderedDict, deque
from threading import Lock

from fastapi import HTTPException
from passlib.context import CryptContext

# Existing PBKDF2 hashes remain verifiable and upgrade on successful authentication.
passwords = CryptContext(schemes=["pbkdf2_sha256"], pbkdf2_sha256__default_rounds=600000,
                         pbkdf2_sha256__min_rounds=600000)
_buckets = OrderedDict()
_guard = Lock()


def csrf_token(request):
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(32)
    return request.session["csrf"]


def check_csrf(request, value):
    expected = request.session.get("csrf")
    if not expected or not value or not secrets.compare_digest(expected, str(value)):
        raise HTTPException(403, "Сессия формы истекла. Обновите страницу.")


def rate_limit(key, count, seconds):
    now = time.monotonic()
    with _guard:
        if key not in _buckets:
            if len(_buckets) >= 4096:
                _buckets.popitem(last=False)
            _buckets[key] = deque()
        bucket = _buckets[key]
        _buckets.move_to_end(key)
        while bucket and now - bucket[0] >= seconds:
            bucket.popleft()
        if len(bucket) >= count:
            raise HTTPException(429, "Слишком много запросов. Повторите позже.",
                                headers={"Retry-After": str(seconds)})
        bucket.append(now)


def client_key(request):
    return request.client.host if request.client else "local"

