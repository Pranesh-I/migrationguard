"""The one place that decides what each organization role may do.

Routes ask for a Permission, never for a role name, so changing who may do
what is a one-line edit here and the tests in test_policy cover every pair.
"""

from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    DEVELOPER = "developer"
    VIEWER = "viewer"


class Permission(StrEnum):
    # Read reports, snapshots, dependency evidence, job history and members.
    VIEW = "view"
    # Upload SQL bundles, start analyses and request reruns.
    ANALYZE = "analyze"
    # Projects, environments, services, deployed versions and telemetry tokens.
    MANAGE_INVENTORY = "manage_inventory"
    # Invitations and role changes.
    MANAGE_MEMBERS = "manage_members"
    # GitHub bindings, disclosure settings and reviewed policy overrides.
    MANAGE_SETTINGS = "manage_settings"


_VIEWER = frozenset({Permission.VIEW})
_DEVELOPER = _VIEWER | {Permission.ANALYZE}
_ADMIN = frozenset(Permission)

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMIN: _ADMIN,
    Role.DEVELOPER: _DEVELOPER,
    Role.VIEWER: _VIEWER,
}


def allows(role: str, permission: Permission) -> bool:
    """Unknown roles get no permissions, so a bad row fails closed."""
    try:
        return permission in ROLE_PERMISSIONS[Role(role)]
    except ValueError:
        return False
