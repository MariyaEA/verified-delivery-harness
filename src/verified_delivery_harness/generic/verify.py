"""Run a product's test suite with bounded recovery for transient failures.

Halden's official change failed on a 310 ms timing assertion under traffic
and never recovered. Two rules follow from it:

1. A failing assertion is a failing check. It is never retried away.
2. Infrastructure failures (the runner timed out or was killed, the test
   process could not start, or every failure is an OS, timeout, connection
   or "database is locked" error) are transient: the suite is re-run, at
   most ``attempts`` times with backoff, in the normal pipeline.

The first failure's diagnostics are kept, sanitized (node IDs, exception
types and a scrubbed first line), even when a retry passes.

Generated tests must not compare wall-clock time; ``wallclock_findings``
rejects them statically before they run.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path

TRANSIENT_TYPES = {
    "TimeoutError",
    "ConnectionError",
    "ConnectionResetError",
    "ConnectionRefusedError",
    "BrokenPipeError",
    "OSError",
    "BlockingIOError",
    "InterruptedError",
    "sqlite3.OperationalError:locked",
}
SCRUB = [
    (re.compile(r"(?i)(bearer|token|key|secret|password)[=: ]+\S+"), r"\1=[redacted]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[email]"),
    (re.compile(r"(/[\w.\-]+){2,}"), "[path]"),
    (re.compile(r"https?://\S+"), "[url]"),
    (re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"), "[long-token]"),
]
WALLCLOCK = re.compile(
    r"assert[^\n]*(time\.(monotonic|perf_counter|time)\(\)|elapsed|duration|_ms\b)[^\n]*[<>]"
)


def scrub(text: str, limit=200) -> str:
    text = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    for pattern, repl in SCRUB:
        text = pattern.sub(repl, text)
    return text[:limit]


@dataclass
class Failure:
    test: str
    type: str
    message: str


@dataclass
class Attempt:
    number: int
    outcome: str  # passed | failed | transient
    returncode: int | None
    passed: int = 0
    failed: int = 0
    failures: list[Failure] = field(default_factory=list)
    reason: str = ""


@dataclass
class Verification:
    passed: bool
    attempts: list[Attempt]

    @property
    def recovered(self):
        return self.passed and len(self.attempts) > 1

    def record(self):
        return {
            "passed": self.passed,
            "recovered": self.recovered,
            "attempts": [asdict(a) for a in self.attempts],
        }

    def summary(self):
        last = self.attempts[-1]
        return f"{last.outcome}: {last.passed} passed, {last.failed} failed, attempts={len(self.attempts)}"


def wallclock_findings(root: Path) -> list[str]:
    found = []
    for path in sorted(Path(root).rglob("test_*.py")):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if WALLCLOCK.search(line):
                found.append(f"{path.name}:{n}")
    return found


def parse_junit(path: Path):
    failures, passed, failed = [], 0, 0
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    for case in root.iter("testcase"):
        problem = case.find("failure")
        if problem is None:
            problem = case.find("error")
        if problem is None:
            if case.find("skipped") is None:
                passed += 1
            continue
        failed += 1
        kind = (problem.get("type") or "").split(".")[-1] or "Unknown"
        message = problem.get("message") or ""
        if kind == "OperationalError" and "locked" in message:
            kind = "sqlite3.OperationalError:locked"
        failures.append(
            Failure(
                test=f"{case.get('classname', '')}::{case.get('name', '')}"[:200],
                type=kind,
                message=scrub(message),
            )
        )
    return passed, failed, failures


class Runner:
    """Runs ``python -m pytest`` in a directory. Injected in tests."""

    def __init__(self, timeout=300.0):
        self.timeout = timeout

    async def __call__(self, path: Path, junit: Path, env: dict) -> tuple[int | None, str]:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
            f"--junitxml={junit}", cwd=path, env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(process.communicate(), self.timeout)
        except asyncio.CancelledError:
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        except TimeoutError:
            process.kill()
            await process.wait()
            return None, "timeout"
        return process.returncode, out.decode(errors="replace")[-2000:]


def safe_env(path: Path) -> dict:
    """No World, Relay, model or forge credentials reach product tests."""
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "VIRTUAL_ENV")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env["PYTHONPATH"] = str(Path(path).resolve())
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


async def verify(path: Path, runner=None, attempts=3, backoff=1.0, sleep=asyncio.sleep) -> Verification:
    runner = runner or Runner()
    history: list[Attempt] = []
    if findings := wallclock_findings(path):
        history.append(
            Attempt(1, "failed", None, failures=[Failure(f, "WallClockAssertion", "") for f in findings[:20]],
                    reason="wall-clock assertion in tests")
        )
        return Verification(False, history)
    for number in range(1, attempts + 1):
        with tempfile.TemporaryDirectory() as tmp:
            junit = Path(tmp) / "junit.xml"
            try:
                code, _output = await runner(path, junit, safe_env(path))
            except OSError as exc:
                code, _output = None, type(exc).__name__
            parsed = parse_junit(junit)
        if code == 0 and parsed and parsed[1] == 0:
            history.append(Attempt(number, "passed", code, passed=parsed[0]))
            return Verification(True, history)
        if parsed is None or code is None or code in (2, 3, 4) and not (parsed and parsed[2]):
            reason = "runner timeout" if code is None else f"no test report (exit {code})"
            history.append(Attempt(number, "transient", code, reason=reason))
        else:
            passed, failed, failures = parsed
            transient = bool(failures) and all(f.type in TRANSIENT_TYPES for f in failures)
            history.append(
                Attempt(number, "transient" if transient else "failed", code, passed, failed, failures,
                        reason="infrastructure errors only" if transient else "assertion or product error")
            )
            if not transient:
                return Verification(False, history)
        if number < attempts:
            await sleep(backoff * 2 ** (number - 1))
    return Verification(False, history)
