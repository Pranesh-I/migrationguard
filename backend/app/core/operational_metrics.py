"""A fixed, payload-free log vocabulary for bounded operator-side aggregation."""

import json
import logging
import re

logger = logging.getLogger("migrationguard.operations")
logger.setLevel(logging.INFO)
if not logger.hasHandlers():
    logger.addHandler(logging.StreamHandler())


def record(path, status, seconds, request_id=None):
    category = (
        "submit"
        if re.fullmatch(r"/api/v1/migrations/[0-9a-fA-F-]{36}/analyses", path)
        else "ingest"
        if path == "/api/v1/telemetry/query-batches"
        else "api"
    )
    logger.info(
        "mg_operation %s",
        json.dumps(
            {
                "category": category,
                "status": int(status),
                "duration_ms": round(max(0, seconds) * 1000, 3),
                **({"request_id": request_id} if request_id else {}),
            }
        ),
    )
