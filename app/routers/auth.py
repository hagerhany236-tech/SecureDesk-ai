from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..db import get_db
from ..deps import get_current_user
from ..models import Tenant, User
from ..schemas import LoginRequest, MeOut, TenantOut, TokenOut
from ..security import DUMMY_HASH, create_access_token, verify_password

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenOut)
def login(body: LoginRequest, db: Session = Depends(get_db)):
    tenant = db.scalar(select(Tenant).where(Tenant.slug == body.tenant.strip().lower()))
    user = None
    if tenant:
        user = db.scalar(
            select(User).where(User.tenant_id == tenant.id, User.email == body.email.strip().lower())
        )
    password_ok = verify_password(body.password, user.password_hash if user else DUMMY_HASH)
    if not (user and password_ok and user.is_active):
        record_audit(db, event_type="auth.login", outcome="failure", tenant_id=tenant.id if tenant else None,
                     user_id=user.id if user else None, details={"email": body.email.strip().lower()[:120]}, commit=True)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid tenant, email or password")
    record_audit(db, event_type="auth.login", outcome="success", tenant_id=user.tenant_id, user_id=user.id, commit=True)
    token, expires_in = create_access_token(user)
    return TokenOut(access_token=token, expires_in=expires_in)


@router.get("/me", response_model=MeOut)
def me(user: User = Depends(get_current_user)):
    return MeOut(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        team=user.team,
        tenant=TenantOut.model_validate(user.tenant),
    )
