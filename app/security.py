from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from .config import get_settings
from .models import User


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False


# Used so login takes similar time whether or not the user exists.
DUMMY_HASH = hash_password("not-a-real-password")


def create_access_token(user: User) -> tuple[str, int]:
    s = get_settings()
    now = datetime.now(timezone.utc)
    expires = timedelta(minutes=s.access_token_minutes)
    payload = {
        "sub": str(user.id),
        "tenant_id": user.tenant_id,
        "role": user.role,
        "iat": now,
        "exp": now + expires,
    }
    token = jwt.encode(payload, s.secret_key, algorithm=s.jwt_algorithm)
    return token, int(expires.total_seconds())


def decode_token(token: str) -> dict:
    s = get_settings()
    return jwt.decode(
        token,
        s.secret_key,
        algorithms=[s.jwt_algorithm],
        options={"require": ["exp", "sub", "tenant_id"]},
    )
