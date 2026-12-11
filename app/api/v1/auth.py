from fastapi import APIRouter, Request, status

from app.core.config import get_settings
from app.core.dependencies import CurrentUser, DbSession
from app.core.exceptions import ConflictError
from app.schemas.auth import LoginRequest, RefreshRequest, RegisterRequest, TokenPair
from app.services import auth_service
from app.services.auth_limit import consume

router = APIRouter(prefix="/auth", tags=["auth"])


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/register", status_code=202)
def register(data: RegisterRequest, db: DbSession, request: Request) -> dict[str, str]:
    consume(db, "register", _ip(request), get_settings().auth_register_limit, 60)
    try:
        auth_service.register_user(db, data)
    except ConflictError:
        db.rollback()
    return {"detail": "Запрос регистрации обработан"}


@router.post("/login")
def login(data: LoginRequest, db: DbSession, request: Request) -> TokenPair:
    consume(db, "login", _ip(request), get_settings().auth_login_limit, 60)
    consume(db, "account", data.email, get_settings().auth_account_limit, 900)
    user = auth_service.authenticate(db, data.email, data.password)
    return auth_service.issue_tokens(db, user)


@router.post("/refresh")
def refresh(data: RefreshRequest, db: DbSession, request: Request) -> TokenPair:
    consume(db, "refresh", _ip(request), get_settings().auth_refresh_limit, 60)
    return auth_service.refresh_tokens(db, data.refresh_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(data: RefreshRequest, db: DbSession, user: CurrentUser) -> None:
    auth_service.logout(db, user, data.refresh_token)
