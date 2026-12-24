from sqlalchemy.orm import Session

from .models import AuditEvent


def record_audit(
    db: Session,
    *,
    event_type: str,
    outcome: str,
    tenant_id: int | None = None,
    user_id: int | None = None,
    tool: str | None = None,
    resource: str | None = None,
    details: dict | None = None,
    commit: bool = False,
) -> AuditEvent:
    """Append one audit event. Never put secrets, passwords or free-text user content in `details`."""
    ev = AuditEvent(
        tenant_id=tenant_id,
        user_id=user_id,
        event_type=event_type,
        outcome=outcome,
        tool=tool,
        resource=resource,
        details=details or {},
    )
    db.add(ev)
    if commit:
        db.commit()
    return ev
