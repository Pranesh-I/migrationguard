"""Establish the versioned platform baseline."""

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Anchor the platform schema before the identity tables are added."""


def downgrade() -> None:
    """Return to the unversioned platform schema."""
