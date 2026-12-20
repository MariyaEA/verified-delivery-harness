"""Audited recovery of one failed generic order: failed -> queued, nothing else.

Generalizes the Halden operator retry (scripts/build_halden.py) for any
generic attempt. Dry run by default; --confirm applies it. Preconditions:
no local Relay process for this attempt, the order exists and is failed, its
World credentials have not expired. Effects:

* a timestamped, never-overwritten copy of the attempt database;
* one row changed: the order's state and stage become "queued" and its note
  records the previous failure (the failure history is also kept in the
  recovery record and the backup);
* every other table and every other column is verified unchanged;
* a ledger row (stage "recovery", provider null: never counted as a model
  call), so model-call and token accounting, the dollar guard, the order's
  retry counter and discovery answers are untouched;
* orders/<id>/recovery-N.json with the before and after rows (no secrets).

It never contacts the World, the Relay or a model. The Relay picks the order
up on its next start (queued orders are rescheduled at startup).
"""

import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verified_delivery_harness.generic.ledger import Ledger


class Blocked(Exception):
    pass


def snapshot(db, skip_order):
    """Digest of every table, with the recovered order's state, stage and note
    left out, so any other change is detected."""
    out = {}
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        for table in tables:
            cols = [r[1] for r in c.execute(f'PRAGMA table_info("{table}")')]
            h = hashlib.sha256()
            for row in c.execute(f'SELECT * FROM "{table}" ORDER BY rowid'):
                record = dict(zip(cols, row, strict=True))
                if table == "orders" and record.get("order_id") == skip_order:
                    for k in ("state", "stage", "note", "updated_at"):
                        record.pop(k, None)
                h.update(json.dumps(record, sort_keys=True, default=str).encode())
            out[table] = h.hexdigest()
    return out


def relay_running(attempt):
    found = subprocess.run(["pgrep", "-f", "verified_delivery_harness.relay"], check=False, capture_output=True, text=True)
    return bool(found.stdout.strip())


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--order", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--data-root", help="a copy of data/attempts, for rehearsing the recovery")
    args = parser.parse_args()
    folder = Path(args.data_root or ROOT / "data" / "attempts") / args.attempt
    db = folder / "harness.sqlite3"
    if not db.is_file():
        raise Blocked("No such attempt database")
    if not args.data_root and relay_running(args.attempt):
        raise Blocked("A Relay process is running: stop it first")
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as c:
        c.row_factory = sqlite3.Row
        row = c.execute("SELECT * FROM orders WHERE order_id=?", (args.order,)).fetchone()
    if row is None:
        raise Blocked("No such order")
    before = {k: row[k] for k in row.keys() if k != "request_json"}  # noqa: SIM118 - sqlite3.Row
    if before["state"] != "failed":
        raise Blocked(f"Order is {before['state']}, not failed")
    world = (json.loads(row["request_json"]).get("world") or {}) if "request_json" in row.keys() else {}  # noqa: SIM118
    expires = world.get("expires_at")
    if expires and datetime.fromisoformat(expires) <= datetime.now(UTC):
        raise Blocked("The order's World credentials have expired")
    revision = subprocess.run(["git", "rev-parse", "--short", "HEAD"], check=False, cwd=ROOT,
                              capture_output=True, text=True).stdout.strip()
    plan = {"attempt": args.attempt, "order": args.order, "from": [before["state"], before["stage"]],
            "to": ["queued", "queued"], "previous_note": before.get("note"), "credentials_expire": expires,
            "harness": revision}
    print(json.dumps({"dry_run": not args.confirm, **plan}, indent=2))
    if not args.confirm:
        return
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = folder / f"harness.sqlite3.before-recovery-{stamp}"
    if backup.exists():
        raise Blocked("Backup name already exists")
    with closing(sqlite3.connect(db)) as src, closing(sqlite3.connect(backup)) as dst:
        src.backup(dst)  # consistent copy, including WAL contents
    backup.chmod(0o600)
    digest_before = snapshot(db, args.order)
    note = f"recovered {stamp} at {revision}: {args.reason} | previous: {before.get('note')}"[:1000]
    with closing(sqlite3.connect(db)) as c, c:
        changed = c.execute("UPDATE orders SET state='queued', stage='queued', note=? "
                            "WHERE order_id=? AND state='failed'", (note, args.order)).rowcount
        if changed != 1:
            raise Blocked("Order changed concurrently; nothing applied")
    digest_after = snapshot(db, args.order)
    if digest_before != digest_after:
        raise Blocked("Unexpected change outside the order's state; restore from " + backup.name)
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as c:
        after = c.execute("SELECT state, stage FROM orders WHERE order_id=?", (args.order,)).fetchone()
    Ledger(folder / "ledger", harness=f"verified-delivery-harness@{revision}").record(
        stage="recovery", step="requeue_failed_order", order_id=args.order, provider=None, model=None,
        outcome="requeued", note=f"{args.reason}; was {before['state']}/{before['stage']}: "
                                 f"{before.get('note')}; backup {backup.name}"[:300])
    orders = folder / "orders" / args.order
    orders.mkdir(parents=True, exist_ok=True)
    n = len(list(orders.glob("recovery-*.json"))) + 1
    record = {**plan, "applied_at": stamp, "backup": backup.name, "after": list(after),
              "other_tables_unchanged": True, "reason": args.reason}
    (orders / f"recovery-{n}.json").write_text(json.dumps(record, indent=2))
    print(json.dumps({"applied": True, "after": list(after), "backup": backup.name,
                      "other_tables_unchanged": True}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Blocked as exc:
        print(f"BLOCKED: {exc}")
        sys.exit(2)
