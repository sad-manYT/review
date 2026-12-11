import secrets
import uuid
from datetime import UTC, datetime
from functools import lru_cache

import jwt
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import AuthenticationError, ConflictError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.models import RefreshToken, User
from app.schemas.auth import RegisterRequest, TokenPair

INVALID_CREDENTIALS_MESSAGE = "Неверный email или пароль"
INVALID_REFRESH_MESSAGE = "Недействительный refresh-токен"
USER_EXISTS_MESSAGE = "Пользователь с таким email или именем уже существует"


@lru_cache
def _dummy_password_hash() -> str:
    return hash_password(secrets.token_urlsafe(16))


def register_user(db: Session, data: RegisterRequest) -> User:
    exists = db.scalar(
        select(User.id).where(
            or_(func.lower(User.email) == data.email, func.lower(User.username) == data.username)
        )
    )
    password_hash = hash_password(data.password)
    if exists:
        raise ConflictError(USER_EXISTS_MESSAGE)

    user = User(
        email=data.email,
        username=data.username,
        password_hash=password_hash,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError(USER_EXISTS_MESSAGE) from None
    db.refresh(user)
    return user


def authenticate(db: Session, email: str, password: str) -> User:
    dummy_hash = _dummy_password_hash()
    user = db.scalar(select(User).where(func.lower(User.email) == email.lower()))
    if user is None:
        verify_password(password, dummy_hash)
        raise AuthenticationError(INVALID_CREDENTIALS_MESSAGE)
    password_hash = user.password_hash
    if not verify_password(password, password_hash) or not user.is_active:
        raise AuthenticationError(INVALID_CREDENTIALS_MESSAGE)
    user = lock_user(db, user.id)
    if user is None or not user.is_active or user.password_hash != password_hash:
        raise AuthenticationError(INVALID_CREDENTIALS_MESSAGE)
    return user


def issue_tokens(db: Session, user: User) -> TokenPair:
    access_token = create_access_token(user.id)
    refresh_token, expires_at = create_refresh_token(user.id)
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_token(refresh_token),
            expires_at=expires_at,
        )
    )
    db.commit()
    return TokenPair(access_token=access_token, refresh_token=refresh_token)


def refresh_tokens(db: Session, refresh_token: str) -> TokenPair:
    try:
        payload = decode_token(refresh_token, "refresh")
    except jwt.InvalidTokenError:
        raise AuthenticationError(INVALID_REFRESH_MESSAGE) from None

    try:
        user_id = uuid.UUID(payload["sub"])
    except ValueError:
        raise AuthenticationError(INVALID_REFRESH_MESSAGE) from None

    # Serialize rotation and account-wide revocation in the same lock order.
    user = lock_user(db, user_id)
    if user is None or not user.is_active:
        raise AuthenticationError(INVALID_REFRESH_MESSAGE)

    stored = db.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_token(refresh_token))
        .with_for_update()
    )
    if (
        stored is None
        or stored.user_id != user_id
        or stored.expires_at.replace(tzinfo=stored.expires_at.tzinfo or UTC) <= datetime.now(UTC)
    ):
        raise AuthenticationError(INVALID_REFRESH_MESSAGE)

    if stored.revoked:
        revoke_all_user_tokens(db, stored.user_id)
        db.commit()
        raise AuthenticationError(INVALID_REFRESH_MESSAGE)

    stored.revoked = True
    return issue_tokens(db, user)


def logout(db: Session, user: User, refresh_token: str) -> None:
    lock_user(db, user.id)
    stored = db.scalar(
        select(RefreshToken)
        .where(
            RefreshToken.token_hash == hash_token(refresh_token),
            RefreshToken.user_id == user.id,
        )
        .with_for_update()
    )
    if stored is not None and not stored.revoked:
        stored.revoked = True
        db.commit()


def lock_user(db: Session, user_id: uuid.UUID) -> User | None:
    return db.get(User, user_id, populate_existing=True, with_for_update={"key_share": True})


def revoke_all_user_tokens(db: Session, user_id: uuid.UUID) -> None:
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked.is_(False))
        .values(revoked=True)
    )
