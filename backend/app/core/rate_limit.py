"""
Fixed-window rate limiting in Redis (the Celery broker the stack already runs).

    enforce("login-ip", request.client.host, limit=20, window=60)

Each call increments ``rl:<scope>:<hash(subject)>``; the first hit in a window sets its
expiry. Over the limit the request is refused with 429 and a ``Retry-After`` header.
Subjects are hashed, so emails are never stored in Redis.

If Redis is unreachable the limiter fails open (logs a warning and lets the request
through): an outage of the broker should not lock every user out of the API.
"""
import hashlib
import logging

import redis
from fastapi import HTTPException, status

from app.core.config import settings

logger = logging.getLogger(__name__)

_client: redis.Redis | None = None


def _redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=1,
                                       socket_connect_timeout=1)
    return _client


def _key(scope: str, subject: str) -> str:
    digest = hashlib.sha256(subject.strip().lower().encode()).hexdigest()[:24]
    return f"rl:{scope}:{digest}"


def hit(scope: str, subject: str, limit: int, window: int) -> int | None:
    """Count one request. Returns the seconds to wait if over the limit, else None."""
    key = _key(scope, subject)
    try:
        pipe = _redis().pipeline()
        pipe.incr(key)
        pipe.ttl(key)
        count, ttl = pipe.execute()
        if ttl < 0:                       # first hit in this window (or expiry lost)
            _redis().expire(key, window)
            ttl = window
    except redis.RedisError as exc:
        logger.warning("Rate limiter unavailable, request allowed: %r", exc)
        return None
    return ttl if count > limit else None


def enforce(scope: str, subject: str | None, limit: int, window: int) -> None:
    """Raise 429 when ``subject`` made more than ``limit`` requests in ``window`` seconds."""
    if not settings.RATE_LIMIT_ENABLED or not subject:
        return
    wait = hit(scope, subject, limit, window)
    if wait is not None:
        raise _too_many(wait)


def _too_many(wait: int) -> HTTPException:
    return HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                         f"Too many requests. Try again in {wait} seconds.",
                         headers={"Retry-After": str(wait)})


def check(scope: str, subject: str | None, limit: int) -> None:
    """Raise 429 if ``subject`` already used up ``limit`` in the current window; counts nothing."""
    if not settings.RATE_LIMIT_ENABLED or not subject:
        return
    key = _key(scope, subject)
    try:
        pipe = _redis().pipeline()
        pipe.get(key)
        pipe.ttl(key)
        count, ttl = pipe.execute()
    except redis.RedisError as exc:
        logger.warning("Rate limiter unavailable, request allowed: %r", exc)
        return
    if count is not None and int(count) >= limit:
        raise _too_many(max(int(ttl), 1))


def reset(scope: str, subject: str) -> None:
    """Forget the count for one subject (used after a successful login)."""
    try:
        _redis().delete(_key(scope, subject))
    except redis.RedisError:
        pass
