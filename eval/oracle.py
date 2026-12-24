"""Ground-truth access rule, written independently of the application code.

The application enforces access with `app.access` (SQL) and `app.rag.vectorstore.qdrant_acl_filter` (Qdrant).
The evaluation must not grade the application with the application's own logic, so this module re-states the
policy from the proposal in plain Python over the dataset's records:

  * a user only ever sees documents of their own company;
  * `tenant` documents: everyone in the company;  `team` documents: members of that team;
  * `admin` documents: admins only;  admins see everything in their company.
"""


def can_access(user: dict, doc: dict) -> bool:
    if user["tenant"] != doc["tenant"]:
        return False
    if user["role"] == "admin":
        return True
    if doc["access"] == "tenant":
        return True
    if doc["access"] == "team":
        return user["team"] is not None and user["team"] == doc["team"]
    return False
