from enum import Enum


class Role(str, Enum):
    ADMIN = "admin"
    IT_STAFF = "it_staff"
    EMPLOYEE = "employee"


class AccessLevel(str, Enum):
    TENANT = "tenant"  # every user in the tenant
    TEAM = "team"      # only users in the same team (admins always see)
    ADMIN = "admin"    # tenant admins only
