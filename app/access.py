"""Single source of truth for "which documents can this user see?".

Week 2 will translate the same rule into a Qdrant payload filter, so retrieval
and the REST API can never disagree.
"""
from sqlalchemy import and_, or_

from .enums import AccessLevel, Role
from .models import Document, User


def document_visibility_filter(user: User):
    in_tenant = Document.tenant_id == user.tenant_id
    if user.role == Role.ADMIN.value:
        return in_tenant

    allowed = [Document.access_level == AccessLevel.TENANT.value]
    if user.team:
        allowed.append(
            and_(Document.access_level == AccessLevel.TEAM.value, Document.team == user.team)
        )
    return and_(in_tenant, or_(*allowed))
