"""The timestamp and UUID cursor used by paginated API lists."""

from datetime import UTC, datetime
from uuid import UUID

from app.core.errors import ApiError


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        date_text, id_text = cursor.split("~", maxsplit=1)
        date, row_id = datetime.fromisoformat(date_text), UUID(id_text)
        if date.utcoffset() is None:
            raise ValueError("timezone required")
        return date.astimezone(UTC), row_id
    except (ValueError, OverflowError) as error:
        raise ApiError(422, "invalid_cursor", "Invalid inventory cursor") from error


def encode_cursor(date: datetime, row_id: UUID) -> str:
    return f"{date.astimezone(UTC).isoformat()}~{row_id}"
