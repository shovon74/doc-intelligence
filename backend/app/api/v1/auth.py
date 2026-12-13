from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import CurrentUser, get_current_user
from app.core import rate_limit
from app.core.config import settings
from app.core.security import create_access_token, hash_password, verify_password
from app.db.models import User
from app.db.session import get_db
from app.schemas.api import Credentials, LoginIn, TokenOut, UserOut

router = APIRouter(prefix="/auth", tags=["Auth"])


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(body: Credentials, request: Request, db: Session = Depends(get_db)):
    rate_limit.enforce("register-ip", _ip(request), settings.RATE_LIMIT_REGISTER_PER_IP, 3600)
    if db.scalar(select(User.id).where(User.email == body.email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists.")
    user = User(email=body.email, password_hash=hash_password(body.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:                       # two registrations raced
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists.")
    db.refresh(user)
    return user


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    rate_limit.enforce("login-ip", _ip(request), settings.RATE_LIMIT_LOGIN_PER_IP, 60)
    # per-email count only goes up on failures (below), so it slows password guessing
    # against one account without locking out its owner after a success
    rate_limit.check("login-email", email, settings.RATE_LIMIT_LOGIN_PER_EMAIL)
    user = db.scalar(select(User).where(User.email == email))
    if not verify_password(body.password, user.password_hash if user else None):
        rate_limit.enforce("login-email", email, settings.RATE_LIMIT_LOGIN_PER_EMAIL, 60)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Email or password is incorrect.",
                            headers={"WWW-Authenticate": "Bearer"})
    rate_limit.reset("login-email", email)
    token, expires_in = create_access_token(user.id)
    return TokenOut(access_token=token, expires_in=expires_in)


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    return db.get(User, user.id)
