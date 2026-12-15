import json
import threading

from datetime import datetime, timezone
from pathlib import Path


LOCK = threading.Lock()

ALLOWED_FIELDS = {
    "run_id",
    "order_id",
    "product_id",
    "request_id",
    "stage",
    "version",
    "harness",
    "model",
    "input_tokens",
    "output_tokens",
    "cost_usd",
    "duration_ms",
    "outcome",
    "status",
    "commit_sha",
    "served_by_version",
    "operation",
    "rules",
    "error_type",
}


def record_event(
    category: str,
    event: dict,
):
    if category not in {
        "ledger",
        "deliveries",
    }:
        raise ValueError("Invalid evidence category")

    folder = Path(category)
    folder.mkdir(exist_ok=True)

    safe_event = {
        key: value
        for key, value in event.items()
        if key in ALLOWED_FIELDS
    }

    safe_event["recorded_at"] = (
        datetime.now(timezone.utc).isoformat()
    )

    path = folder / "events.jsonl"

    with LOCK:
        with path.open("a", encoding="utf-8") as file:
            file.write(
                json.dumps(
                    safe_event,
                    ensure_ascii=False,
                ) + "\n"
            )

    return path