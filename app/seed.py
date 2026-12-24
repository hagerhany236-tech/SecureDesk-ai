"""Idempotent demo data: two tenants with admin / IT staff / employees in two teams."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import Base, SessionLocal, engine
from .enums import Role
from .models import Asset, Tenant, User
from .security import hash_password

TENANTS = [
    {"slug": "acme", "name": "Acme Corp", "domain": "acme.com"},
    {"slug": "globex", "name": "Globex Industries", "domain": "globex.com"},
]

USERS = [  # (local part, full name, role, team)
    ("admin", "Admin", Role.ADMIN, None),
    ("it", "IT Support", Role.IT_STAFF, "it"),
    ("emp.eng", "Engineering Employee", Role.EMPLOYEE, "engineering"),
    ("emp.sales", "Sales Employee", Role.EMPLOYEE, "sales"),
]


# (tag, type, model, serial, status, location, assigned local-part or None)
ASSETS = [
    ("LAP-1001", "laptop", "Dell Latitude 5440", "SN-DL5440-001", "in_use", "HQ floor 2", "emp.eng"),
    ("MON-1002", "monitor", "Dell U2723QE", "SN-DU2723-002", "in_use", "HQ floor 2", "emp.eng"),
    ("LAP-1003", "laptop", "MacBook Pro 14", "SN-MBP14-003", "in_use", "HQ floor 3", "emp.sales"),
    ("LAP-1004", "laptop", "Lenovo ThinkPad T14", "SN-LT14-004", "in_stock", "IT storage", None),
    ("PHN-1005", "phone", "iPhone 15", "SN-IP15-005", "repair", "IT bench", "emp.sales"),
    ("LAP-1006", "laptop", "Dell Latitude 5440", "SN-DL5440-006", "in_use", "IT office", "it"),
]


def seed(db: Session, password: str) -> None:
    pw_hash = hash_password(password)
    for t in TENANTS:
        tenant = db.scalar(select(Tenant).where(Tenant.slug == t["slug"]))
        if tenant is None:
            tenant = Tenant(slug=t["slug"], name=t["name"])
            db.add(tenant)
            db.flush()
        for local, name, role, team in USERS:
            email = f"{local}@{t['domain']}"
            exists = db.scalar(select(User).where(User.tenant_id == tenant.id, User.email == email))
            if exists is None:
                db.add(
                    User(
                        tenant_id=tenant.id,
                        email=email,
                        full_name=f"{name} ({tenant.name})",
                        password_hash=pw_hash,
                        role=role.value,
                        team=team,
                    )
                )
        db.flush()
        by_email = {u.email: u for u in db.scalars(select(User).where(User.tenant_id == tenant.id)).all()}
        for tag, a_type, model, serial, a_status, location, owner in ASSETS:
            if db.scalar(select(Asset).where(Asset.tenant_id == tenant.id, Asset.asset_tag == tag)) is None:
                owner_user = by_email.get(f"{owner}@{t['domain']}") if owner else None
                db.add(Asset(tenant_id=tenant.id, asset_tag=tag, asset_type=a_type, model=model,
                             serial_number=f"{t['slug'].upper()}-{serial}", status=a_status, location=location,
                             assigned_to_id=owner_user.id if owner_user else None))
    db.commit()


if __name__ == "__main__":
    Base.metadata.create_all(engine)
    with SessionLocal() as session:
        seed(session, get_settings().seed_password)
    print("Seed complete: tenants acme, globex")
