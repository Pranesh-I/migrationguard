import pytest

from app.domain.policy import Permission, Role, allows

pytestmark = pytest.mark.unit

# The whole role matrix, written out so any policy change must update this table.
EXPECTED = {
    Role.ADMIN: set(Permission),
    Role.DEVELOPER: {Permission.VIEW, Permission.ANALYZE},
    Role.VIEWER: {Permission.VIEW},
}


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("permission", list(Permission))
def test_role_matrix(role, permission):
    assert allows(role.value, permission) is (permission in EXPECTED[role])


@pytest.mark.parametrize("role", ["owner", "", "ADMIN"])
def test_unknown_roles_fail_closed(role):
    assert not any(allows(role, permission) for permission in Permission)
