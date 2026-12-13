import uuid

import pytest
import redis
from fastapi import HTTPException

from app.core import rate_limit
from app.core.config import settings


@pytest.fixture
def limits_on(monkeypatch):
    try:
        rate_limit._redis().ping()
    except redis.RedisError as e:                       # pragma: no cover
        pytest.skip(f"Redis not available: {e}")
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)


@pytest.mark.unit
def test_enforce_allows_up_to_the_limit_then_429_with_retry_after(limits_on):
    subject = f"user-{uuid.uuid4()}"
    for _ in range(3):
        rate_limit.enforce("test", subject, limit=3, window=60)
    with pytest.raises(HTTPException) as exc:
        rate_limit.enforce("test", subject, limit=3, window=60)
    assert exc.value.status_code == 429
    assert 0 < int(exc.value.headers["Retry-After"]) <= 60
    rate_limit.enforce("test", f"other-{uuid.uuid4()}", limit=3, window=60)   # per subject
    rate_limit.reset("test", subject)
    rate_limit.enforce("test", subject, limit=3, window=60)                  # reset clears


@pytest.mark.unit
def test_subjects_are_hashed_in_redis(limits_on):
    email = f"{uuid.uuid4()}@example.com"
    rate_limit.enforce("test", email, limit=5, window=60)
    assert not rate_limit._redis().keys(f"*{email}*")
    rate_limit.reset("test", email)


@pytest.mark.unit
def test_redis_outage_fails_open(monkeypatch):
    class Down:
        def pipeline(self):
            raise redis.ConnectionError("down")
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(rate_limit, "_client", Down())
    for _ in range(10):
        rate_limit.enforce("test", "anyone", limit=1, window=60)
        rate_limit.check("test", "anyone", limit=1)


@pytest.mark.unit
def test_login_locks_an_email_after_failed_attempts(limits_on, client, mock_db, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_PER_EMAIL", 3)
    mock_db.scalar.return_value = None                  # unknown user: every attempt fails
    email = f"{uuid.uuid4()}@example.com"
    body = {"email": email, "password": "wrong-password"}
    codes = [client.post("/api/v1/auth/login", json=body).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 429, 429]
    r = client.post("/api/v1/auth/login", json=body)
    assert r.json()["error"]["code"] == "RATE_LIMITED" and "Retry-After" in r.headers
    rate_limit.reset("login-email", email)
    rate_limit.reset("login-ip", "testclient")


@pytest.mark.unit
def test_upload_is_limited_per_user(limits_on, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_UPLOAD_PER_USER", 2)
    user = str(uuid.uuid4())
    for _ in range(2):
        rate_limit.enforce("upload-user", user, settings.RATE_LIMIT_UPLOAD_PER_USER, 60)
    with pytest.raises(HTTPException):
        rate_limit.enforce("upload-user", user, settings.RATE_LIMIT_UPLOAD_PER_USER, 60)
    rate_limit.reset("upload-user", user)
