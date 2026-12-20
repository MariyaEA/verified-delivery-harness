"""Claude Code CLI provider: headless, schema-checked, opt-in, never handles the login."""
import json
import os
import stat

import pytest

from verified_delivery_harness.generic.analysis import AnalysisEnvelope
from verified_delivery_harness.generic.models import (
    ClaudeCodeProvider,
    ProviderError,
    make_provider,
)


def fake_cli(tmp_path, payload):
    log = tmp_path / "seen.json"
    script = tmp_path / "claude"
    script.write_text(f"""#!/usr/bin/env python3
import json, os, sys
stdin = sys.stdin.read()
json.dump({{"argv": sys.argv[1:], "env": sorted(os.environ), "stdin": stdin}}, open({str(log)!r}, "w"))
print({json.dumps(json.dumps(payload))})
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script, log


@pytest.mark.asyncio
async def test_structured_output_and_isolation(tmp_path, monkeypatch):
    out = {"subtype": "success", "is_error": False, "structured_output": {"requirements_json": "[]"},
           "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7}}
    script, log = fake_cli(tmp_path, out)
    monkeypatch.setenv("CLAUDE_CODE_BIN", str(script))
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-secret-should-not-pass")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    text, usage = await ClaudeCodeProvider().generate("sonnet", "sys", {"order": "x"}, AnalysisEnvelope)
    assert json.loads(text) == {"requirements_json": "[]"} and usage == {"input_tokens": 15, "output_tokens": 7}
    seen = json.loads(log.read_text())
    assert "NVIDIA_API_KEY" not in seen["env"] and json.loads(seen["stdin"]) == {"order": "x"}
    argv = seen["argv"]
    assert argv[argv.index("--tools") + 1] == "" and "--json-schema" in argv and "--no-session-persistence" in argv


@pytest.mark.asyncio
async def test_errors_and_api_key_refusal(tmp_path, monkeypatch):
    script, _ = fake_cli(tmp_path, {"subtype": "error_max_turns", "is_error": True})
    monkeypatch.setenv("CLAUDE_CODE_BIN", str(script))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ProviderError):
        await ClaudeCodeProvider().generate("sonnet", "s", {}, AnalysisEnvelope)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "would-bill")
    with pytest.raises(ProviderError) as exc:
        await ClaudeCodeProvider().generate("sonnet", "s", {}, AnalysisEnvelope)
    assert exc.value.reason == "api_key_would_bill"


def test_opt_in_only(tmp_path, monkeypatch):
    script, _ = fake_cli(tmp_path, {})
    monkeypatch.setenv("CLAUDE_CODE_BIN", str(script))
    monkeypatch.delenv("HARNESS_MODEL_PROVIDERS", raising=False)
    assert make_provider("claude-code") is None
    monkeypatch.setenv("HARNESS_MODEL_PROVIDERS", "gemini,claude-code")
    assert isinstance(make_provider("claude-code"), ClaudeCodeProvider)
    assert os.environ["CLAUDE_CODE_BIN"] == str(script)
