"""Attempt-local paths and checks for newly delivered orders."""

import os
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit


def directory():
    name = os.environ.get("HALDEN_ATTEMPT", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
        raise ValueError("Set HALDEN_ATTEMPT to a unique attempt name")
    return Path("data") / "attempts" / name


def database():
    return directory() / "harness.sqlite3"


def reserved_order(order_id):
    return isinstance(order_id, str) and order_id.casefold().startswith(
        ("check-", "local-order-")
    )


def check_order(db, order):
    # Check traffic must have been isolated before reaching the live path.
    if reserved_order(order["order_id"]):
        raise ValueError("Reserved order ID")
    run = order["run_id"]
    if (
        not isinstance(run, str)
        or run.casefold().startswith(("check-", "local-run-"))
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run)
        or Path(f"conversations/{run}-discovery.json").exists()
    ):
        raise ValueError("Invalid or historical run")
    original = db.original()
    if original and (
        original["run_id"] != run
        or (
            order["kind"] == "new_product" and original["order_id"] != order["order_id"]
        )
    ):
        raise ValueError("Attempt already bound")
    if order["kind"] == "change" and (
        not original or order["product_id"] != original["product_id"]
    ):
        raise ValueError("Unexpected change order")
    if (
        order["kind"] == "new_product"
        and "halden" not in order["client_name"].casefold()
    ):
        raise ValueError("Unexpected client")
    world = order["world"]
    url = urlsplit(world["mcp_url"])
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or not world["app_token"]
        or not world["factory_token"]
        or world["factory_token"] == world["app_token"]
        or datetime.fromisoformat(world["expires_at"]) <= datetime.now(UTC)
    ):
        raise ValueError("Invalid World configuration")


def budget(deadline, now=None):
    if deadline is None:
        return 110.0
    try:
        if isinstance(deadline, (int, float)):
            end = datetime.fromtimestamp(
                deadline / 1000 if deadline > 1e11 else deadline, UTC
            )
        else:
            end = datetime.fromisoformat(deadline)
        return min(
            110.0, max(0.01, (end - (now or datetime.now(UTC))).total_seconds() - 5)
        )
    except (ValueError, TypeError, OverflowError, OSError):
        return 8.0
