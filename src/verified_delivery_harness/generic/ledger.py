"""Stage ledger. Records what was measured and marks what was not.

Each entry: order, stage, provider, model, harness identity (git SHA, marked
+dirty when source, tests or scripts differ), configuration fingerprint, start
and end (UTC), duration, input and output tokens, cost, outcome and commit. Tokens
come only from provider usage metadata. Cost is computed only when a price
table is configured (HARNESS_MODEL_PRICES); otherwise it is null with
cost_source "unavailable". Nothing is estimated.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

_LOCK = threading.Lock()
FIELDS = (
    "order_id",
    "run_id",
    "product_id",
    "stage",
    "step",
    "provider",
    "model",
    "harness",
    "started_at",
    "ended_at",
    "duration_ms",
    "input_tokens",
    "output_tokens",
    "cost_usd",
    "cost_source",
    "budget_usd",
    "outcome",
    "commit_sha",
    "version",
    "note",
    "config",
)

# Settings that decide routing, limits and behavior. Values whose name marks
# them as credentials are never read into the fingerprint.
CONFIG_PREFIXES = ("HARNESS_", "GEMINI_", "OPENROUTER_", "NVIDIA_", "CLAUDE_CODE_")
SECRET_PARTS = ("KEY", "TOKEN", "SECRET", "PASS", "PRIVATE", "CREDENTIAL")


def config_fingerprint(environ=None) -> str:
    """A short digest of the non-secret configuration in force, so two ledger
    rows can be compared for "same settings" without storing any value."""
    import hashlib

    env = os.environ if environ is None else environ
    items = sorted((k, v) for k, v in env.items()
                   if k.startswith(CONFIG_PREFIXES) and not any(part in k.upper() for part in SECRET_PARTS))
    return "cfg-" + hashlib.sha256(json.dumps(items).encode()).hexdigest()[:12]


def harness_identity() -> str:
    root = Path(__file__).resolve().parents[3]
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "src", "tests", "scripts"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
        return f"verified-delivery-harness@{sha}{'+dirty' if dirty else ''}"
    except (OSError, subprocess.SubprocessError):
        return "verified-delivery-harness@unknown"


def prices():
    try:
        table = json.loads(os.getenv("HARNESS_MODEL_PRICES", "") or "{}")
    except json.JSONDecodeError:
        return {}
    return table if isinstance(table, dict) else {}


def cost(model, input_tokens, output_tokens):
    price = prices().get(model or "")
    if not isinstance(price, dict) or input_tokens is None or output_tokens is None:
        return None, "unavailable"
    try:
        value = (
            input_tokens * float(price["input_per_mtok"])
            + output_tokens * float(price["output_per_mtok"])
        ) / 1_000_000
    except (KeyError, TypeError, ValueError):
        return None, "unavailable"
    return round(value, 6), "configured_price_table"


class Ledger:
    def __init__(self, folder: Path, harness: str | None = None):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "stages.jsonl"
        self.harness = harness or harness_identity()

    def record(self, **entry):
        entry.setdefault("harness", self.harness)
        entry.setdefault("config", config_fingerprint())
        if "cost_usd" not in entry:
            entry["cost_usd"], entry["cost_source"] = cost(
                entry.get("model"), entry.get("input_tokens"), entry.get("output_tokens")
            )
        safe = {k: entry.get(k) for k in FIELDS}
        with _LOCK, self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(safe, ensure_ascii=False) + "\n")
        return safe

    @contextmanager
    def stage(self, stage, **fields):
        """Time a stage. The body may set fields on the yielded dict."""
        started = datetime.now(UTC)
        t0 = time.perf_counter()
        entry = dict(fields)
        entry.setdefault("provider", "harness")
        entry.setdefault("model", None)
        try:
            yield entry
        except BaseException as exc:
            entry.setdefault("outcome", f"failed:{type(exc).__name__}")
            raise
        finally:
            entry.setdefault("outcome", "ok")
            self.record(
                stage=stage,
                started_at=started.isoformat(),
                ended_at=datetime.now(UTC).isoformat(),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                **entry,
            )

    def entries(self):
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line]
