from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import require_roles
from ..enums import Role
from ..models import User
from ..schemas import UserCreate, UserOut, UserUpdate
from ..security import hash_password

router = APIRouter(prefix="/admin/users", tags=["admin"])
admin_only = require_roles(Role.ADMIN)


@router.get("", response_model=list[UserOut])
def list_users(admin: User = Depends(admin_only), db: Session = Depends(get_db)):
    return db.scalars(select(User).where(User.tenant_id == admin.tenant_id).order_by(User.id)).all()


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(body: UserCreate, admin: User = Depends(admin_only), db: Session = Depends(get_db)):
    user = User(
        tenant_id=admin.tenant_id,  # always the admin's own tenant
        email=body.email.strip().lower(),
        full_name=body.full_name,
        password_hash=hash_password(body.password),
        role=body.role.value,
        team=body.team,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A user with this email already exists")
    return user


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: int, body: UserUpdate, admin: User = Depends(admin_only), db: Session = Depends(get_db)
):
    user = db.scalar(select(User).where(User.id == user_id, User.tenant_id == admin.tenant_id))
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    if user.id == admin.id and (
        body.is_active is False or (body.role is not None and body.role != Role.ADMIN)
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Admins cannot demote or deactivate themselves")
    data = body.model_dump(exclude_unset=True)
    if "role" in data and body.role is not None:
        user.role = body.role.value
    if "team" in data:
        user.team = body.team
    if "is_active" in data and body.is_active is not None:
        user.is_active = body.is_active
    db.commit()
    return user
