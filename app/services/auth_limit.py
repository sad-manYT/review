import hashlib
import time

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.exceptions import AppError
from app.models.auth_limit import AuthLimit


class RateLimitError(AppError):
    status_code = 429
    default_detail = "Слишком много запросов. Повторите позже"


def consume(db, scope, identity, limit, seconds):
    key = scope + ":" + hashlib.sha256(identity.encode()).hexdigest()
    window = int(time.time()) // seconds * seconds
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    stmt = insert(AuthLimit).values(key=key, window=window, count=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=["key", "window"],
        set_={"count": AuthLimit.count + 1},
        where=AuthLimit.count < limit,
    ).returning(AuthLimit.count)
    allowed = db.scalar(stmt)
    db.commit()
    if allowed is None:
        raise RateLimitError()
