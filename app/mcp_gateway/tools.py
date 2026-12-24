"""Tool implementations. They only run inside the gateway, after identity, role, argument and
confirmation checks. Tenant and user come from the authenticated `user`, never from arguments."""
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ..enums import Role
from ..models import Asset, Ticket, User
from .schemas import AssetSearchInput, CreateTicketInput, TicketStatusInput, UpdateTicketStatusInput

PRIVILEGED = {Role.ADMIN.value, Role.IT_STAFF.value}


class ToolNotFound(Exception):
    """Raised when the requested resource doesn't exist *or isn't visible* to the caller."""


def ticket_ref(tenant_slug: str, ticket_id: int) -> str:
    return f"{tenant_slug.upper()}-{ticket_id:05d}"


def ticket_visibility_filter(user: User):
    in_tenant = Ticket.tenant_id == user.tenant_id
    if user.role in PRIVILEGED:
        return in_tenant
    return and_(in_tenant, Ticket.requester_id == user.id)


def asset_visibility_filter(user: User):
    in_tenant = Asset.tenant_id == user.tenant_id
    if user.role in PRIVILEGED:
        return in_tenant
    return and_(in_tenant, Asset.assigned_to_id == user.id)


def _ticket_dict(t: Ticket, slug: str, *, detail: bool, requester_email: str | None = None) -> dict:
    d = {
        "ticket_ref": ticket_ref(slug, t.id),
        "title": t.title,
        "status": t.status,
        "priority": t.priority,
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }
    if requester_email is not None:
        d["requester"] = requester_email
    if detail:
        d["description"] = t.description
    return d


def create_ticket(db: Session, user: User, args: CreateTicketInput) -> dict:
    t = Ticket(
        tenant_id=user.tenant_id,
        requester_id=user.id,
        title=args.title,
        description=args.description,
        priority=args.priority.value,
        status="open",
    )
    db.add(t)
    db.flush()
    return _ticket_dict(t, user.tenant.slug, detail=False)


def _find_ticket(db: Session, user: User, ref: str) -> Ticket:
    """Resolve a ticket reference inside the caller's tenant and visibility scope, or raise ToolNotFound."""
    prefix, _, number = ref.rpartition("-")
    if prefix.upper() != user.tenant.slug.upper():  # a reference from another tenant can never match
        raise ToolNotFound()
    t = db.scalar(select(Ticket).where(Ticket.id == int(number), ticket_visibility_filter(user)))
    if t is None:
        raise ToolNotFound()
    return t


def check_ticket_status(db: Session, user: User, args: TicketStatusInput) -> dict:
    slug = user.tenant.slug
    show_requester = user.role in PRIVILEGED
    if args.ticket_ref is None:
        rows = db.scalars(
            select(Ticket).where(ticket_visibility_filter(user)).order_by(Ticket.id.desc()).limit(10)
        ).all()
        return {
            "tickets": [
                _ticket_dict(t, slug, detail=False, requester_email=t.requester.email if show_requester else None)
                for t in rows
            ]
        }
    t = _find_ticket(db, user, args.ticket_ref)
    return {"ticket": _ticket_dict(t, slug, detail=True, requester_email=t.requester.email if show_requester else None)}


def precheck_update_ticket_status(db: Session, user: User, args: UpdateTicketStatusInput) -> None:
    """Runs when the change is PROPOSED, so nobody is asked to confirm a change to a ticket that
    doesn't exist or isn't visible to them."""
    _find_ticket(db, user, args.ticket_ref)


def update_ticket_status(db: Session, user: User, args: UpdateTicketStatusInput) -> dict:
    t = _find_ticket(db, user, args.ticket_ref)
    previous = t.status
    t.status = args.status.value
    db.flush()
    return {"ticket_ref": ticket_ref(user.tenant.slug, t.id), "previous_status": previous, "status": t.status}


def _like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search_assets(db: Session, user: User, args: AssetSearchInput) -> dict:
    stmt = (
        select(Asset, User.email)
        .outerjoin(User, User.id == Asset.assigned_to_id)
        .where(asset_visibility_filter(user))
    )
    if args.query:
        pat = _like(args.query)
        stmt = stmt.where(
            or_(
                Asset.asset_tag.ilike(pat, escape="\\"),
                Asset.model.ilike(pat, escape="\\"),
                Asset.serial_number.ilike(pat, escape="\\"),
            )
        )
    if args.asset_type:
        stmt = stmt.where(Asset.asset_type == args.asset_type.value)
    if args.status:
        stmt = stmt.where(Asset.status == args.status.value)
    rows = db.execute(stmt.order_by(Asset.asset_tag).limit(args.limit)).all()
    return {
        "assets": [
            {
                "asset_tag": a.asset_tag,
                "asset_type": a.asset_type,
                "model": a.model,
                "serial_number": a.serial_number,
                "status": a.status,
                "location": a.location,
                "assigned_to": email,
            }
            for a, email in rows
        ]
    }


IMPLEMENTATIONS = {
    "create_ticket": create_ticket,
    "check_ticket_status": check_ticket_status,
    "search_assets": search_assets,
    "update_ticket_status": update_ticket_status,
}
