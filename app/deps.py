import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .db import get_db
from .enums import Role
from .models import User
from .security import decode_token

_bearer = HTTPBearer(auto_error=False)


def _unauth() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    """Tenant and role always come from the database row, never from request input.
    The token only identifies the user; its claims must agree with the DB."""
    if creds is None:
        raise _unauth()
    try:
        payload = decode_token(creds.credentials)
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, ValueError):
        raise _unauth()
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise _unauth()
    if payload["tenant_id"] != user.tenant_id or payload.get("role") != user.role:
        raise _unauth()  # stale or forged claims (e.g. role changed since login)
    return user


def require_roles(*roles: Role):
    allowed = {r.value for r in roles}

    def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient role")
        return user

    return checker
