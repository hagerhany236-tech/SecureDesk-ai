"""Short-lived signed identity for MCP calls.

The backend mints this from the authenticated session and passes it out-of-band in the MCP request
`_meta` — it is never a tool argument, so an LLM can neither see nor forge it. The `aud` claim keeps
it distinct from login tokens (a login token is not accepted here, and this is not accepted as a login)."""
from datetime import datetime, timedelta, timezone

import jwt

from ..config import get_settings
from ..models import User

AUDIENCE = "securedesk-mcp"
TTL = timedelta(seconds=60)


def mint_context_token(user: User) -> str:
    s = get_settings()
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": str(user.id), "tid": user.tenant_id, "aud": AUDIENCE, "iat": now, "exp": now + TTL},
        s.secret_key,
        algorithm=s.jwt_algorithm,
    )


def verify_context_token(token: str) -> tuple[int, int]:
    s = get_settings()
    payload = jwt.decode(
        token,
        s.secret_key,
        algorithms=[s.jwt_algorithm],
        audience=AUDIENCE,
        options={"require": ["exp", "sub", "tid", "aud"]},
    )
    return int(payload["sub"]), int(payload["tid"])
