"""Opt-in SQLAlchemy runtime telemetry for a single PostgreSQL target engine."""

from .adapter import TelemetryAdapter
from .resolver import SnapshotResolver

__all__ = ["SnapshotResolver", "TelemetryAdapter"]
