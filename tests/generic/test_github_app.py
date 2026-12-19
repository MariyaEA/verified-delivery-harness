"""GitHub App publishing: token minting and renewal, organization repository
and issue creation, git authentication and bot identity verification.
GitHub's API and the gh CLI are mocked; the token logic, forge and git
credential handling are the production code."""

import json
import subprocess
from datetime import UTC, datetime

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from verified_delivery_harness.generic import forge as forge_mod
from verified_delivery_harness.generic import github_app
from verified_delivery_harness.generic.builder import scan, secret_values
from verified_delivery_harness.generic.forge import ForgeError, GitHubForge
from verified_delivery_harness.generic.github_app import AppAuthError, AppTokens

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                        serialization.NoEncryption()).decode()
PUBLIC = KEY.public_key()


class FakeGitHub:
    def __init__(self, now):
        self.now = now
        self.minted = 0
        self.fail = []  # status codes to return before succeeding
        self.permissions = dict(github_app.PERMISSIONS)
        self.installation = {"account": {"login": "MariyaEA-Factory", "type": "Organization"},
                             "repository_selection": "all"}
        self.requests = []

    def handler(self, request):
        self.requests.append(request)
        auth = request.headers["Authorization"].removeprefix("Bearer ")
        if request.url.path.startswith("/app"):
            claims = jwt.decode(auth, PUBLIC, algorithms=["RS256"], options={"verify_iat": False, "verify_exp": False,
                                                                               "verify_nbf": False})
            assert claims["iat"] <= self.now() < claims["exp"]  # valid on the test clock
            assert claims["iss"] == "4242" and claims["exp"] - claims["iat"] <= 600
        if self.fail:
            return httpx.Response(self.fail.pop(0), json={"message": "nope"})
        path = request.url.path
        if path == "/app/installations/99/access_tokens":
            assert json.loads(request.content) == {"permissions": github_app.PERMISSIONS}
            self.minted += 1
            expires = datetime.fromtimestamp(self.now() + 3600, UTC).isoformat().replace("+00:00", "Z")
            return httpx.Response(201, json={"token": f"ghs_installationtoken{self.minted:04d}abcdefghijklmnop",
                                             "expires_at": expires, "permissions": self.permissions})
        if path == "/app/installations/99":
            return httpx.Response(200, json=self.installation)
        if path == "/app":
            return httpx.Response(200, json={"slug": "larkspur-harness", "id": 4242})
        if path == "/users/larkspur-harness[bot]":
            assert auth.startswith("ghs_")
            return httpx.Response(200, json={"id": 1234567, "login": "larkspur-harness[bot]"})
        return httpx.Response(404, json={"message": "Not Found"})


@pytest.fixture
def gh(monkeypatch):
    clock = {"t": 1_800_000_000.0}
    fake = FakeGitHub(lambda: clock["t"])
    tokens = AppTokens("4242", "99", PEM, api="https://api.test", transport=httpx.MockTransport(fake.handler),
                       clock=lambda: clock["t"], sleep=lambda s: None)
    monkeypatch.setenv("HARNESS_GIT_NAME", "larkspur-harness[bot]")
    monkeypatch.setenv("HARNESS_GIT_EMAIL", "1234567+larkspur-harness[bot]@users.noreply.github.com")
    monkeypatch.delenv("HARNESS_GH_TOKEN", raising=False)
    return fake, tokens, clock


def test_tokens_are_cached_and_renewed_before_expiry(gh):
    fake, tokens, clock = gh
    first = tokens.token()
    assert tokens.token() == first and fake.minted == 1
    clock["t"] += 3600 - github_app.RENEW_BEFORE_S - 1   # still more than 10 minutes left
    assert tokens.token() == first
    clock["t"] += 2                                     # under 10 minutes left: renewed
    second = tokens.token()
    assert second != first and fake.minted == 2
    tokens.invalidate()
    assert tokens.token() != second and fake.minted == 3
    assert {first, second} <= set(github_app.issued_tokens())


def test_transient_errors_retry_and_permanent_errors_stop(gh):
    fake, tokens, _ = gh
    fake.fail = [502, 429]
    assert tokens.token().startswith("ghs_")
    tokens.invalidate()
    fake.fail = [401]
    before = len(fake.requests)
    with pytest.raises(AppAuthError, match=r"refused \(401\)"):
        tokens.token()
    assert len(fake.requests) == before + 1  # no retry on a permanent error
    fake.fail = [503, 503, 503]
    with pytest.raises(AppAuthError, match=r"failed \(503\)"):
        tokens.token()


def test_a_token_missing_a_publishing_permission_is_refused(gh):
    fake, tokens, _ = gh
    fake.permissions = {"contents": "write", "metadata": "read"}
    with pytest.raises(AppAuthError, match="administration, issues"):
        tokens.token()


def test_private_key_must_be_owner_only(tmp_path):
    key = tmp_path / "app.pem"
    key.write_text(PEM)
    key.chmod(0o644)
    with pytest.raises(AppAuthError, match="chmod 600"):
        github_app.read_private_key(key)
    key.chmod(0o600)
    assert github_app.read_private_key(key) == PEM
    with pytest.raises(AppAuthError, match="not a valid RSA key"):
        AppTokens("1", "2", "not a key").app_jwt()


NOT_FOUND = '{"message":"Not Found","documentation_url":"https://docs.github.com/rest","status":"404"}'


class FakeGh:
    """Records gh/git subprocess calls and answers like the real gh: (exit
    code, stdout), with GitHub's error body on stdout when a request fails."""

    def __init__(self):
        self.calls = []
        self.repos = set()
        self.issues = []
        self.lookup = None  # e.g. (1, error body) to simulate a failing lookup

    async def __call__(self, *args, cwd=None, env=None):
        self.calls.append((args, env))
        assert env["GH_TOKEN"].startswith(("ghs_", "github_pat_"))
        assert not any(env["GH_TOKEN"] in a for a in args)  # never in argv
        if args[:2] == ("gh", "api") and args[2] == "users/MariyaEA-Factory":
            return 0, "Organization"
        if args[:2] == ("gh", "api") and args[2].startswith("repos/") and len(args) == 5:
            if self.lookup:
                return self.lookup
            full = args[2].removeprefix("repos/")
            return (0, full) if full in self.repos else (1, NOT_FOUND)
        if args[:4] == ("gh", "api", "-X", "POST") and args[4].endswith("/repos"):
            self.repos.add("MariyaEA-Factory/" + args[6].removeprefix("name="))
            return 0, "ok"
        if args[:3] == ("gh", "api", "--paginate"):
            if args[3].split("/issues")[0].removeprefix("repos/") not in self.repos:
                return 1, NOT_FOUND
            return 0, "\n".join(json.dumps({"number": n, "title": t}) for n, t in self.issues)
        if args[:4] == ("gh", "api", "-X", "POST") and args[4].endswith("/issues"):
            self.issues.append((len(self.issues) + 1, args[6].removeprefix("title=")))
            return 0, str(len(self.issues))
        if args[:2] == ("git", "ls-remote"):
            return 0, "abc123\trefs/heads/main"
        raise AssertionError(args)


@pytest.mark.asyncio
async def test_app_forge_creates_org_repo_and_issue_and_verifies_bot(gh, monkeypatch):
    fake, tokens, _ = gh
    calls = FakeGh()
    monkeypatch.setattr(forge_mod, "run_status", calls)
    forge = GitHubForge("MariyaEA-Factory", "private", tokens)
    url = await forge.ensure_repo("lark-product")
    assert url == "https://github.com/MariyaEA-Factory/lark-product.git"
    create = next(a for a, _ in calls.calls if a[:4] == ("gh", "api", "-X", "POST"))
    assert create[4] == "orgs/MariyaEA-Factory/repos" and "private=true" in create
    assert fake.minted == 1  # re-minted lazily after creation
    assert await forge.ensure_issue("lark-product", "Build 1.0.0", "body") == 1
    assert fake.minted == 2
    assert await forge.ensure_issue("lark-product", "Build 1.0.0", "body") == 1  # idempotent
    await forge.ensure_repo("lark-product")  # exists: no second create
    assert sum(a[:4] == ("gh", "api", "-X", "POST") and a[4].endswith("/repos") for a, _ in calls.calls) == 1
    assert await forge.remote_head("lark-product") == "abc123"


@pytest.mark.asyncio
@pytest.mark.parametrize("problem, message", [
    ("identity", "HARNESS_GIT_NAME=larkspur-harness\\[bot\\]"),
    ("owner", "does not belong"),
    ("personal", "requires HARNESS_GH_OWNER to be an organization"),
    ("selected", "cover all repositories"),
])
async def test_app_forge_refuses_wrong_identity_or_installation(gh, monkeypatch, problem, message):
    fake, tokens, _ = gh
    calls = FakeGh()
    monkeypatch.setattr(forge_mod, "run_status", calls)
    if problem == "identity":
        monkeypatch.setenv("HARNESS_GIT_NAME", "Verified Delivery Harness")
    elif problem == "owner":
        fake.installation["account"]["login"] = "someone-else"
    elif problem == "personal":
        fake.installation["account"]["type"] = "User"
    else:
        fake.installation["repository_selection"] = "selected"
    with pytest.raises(ForgeError, match=message):
        await GitHubForge("MariyaEA-Factory", "private", tokens).ensure_repo("lark-product")
    assert not any(a[:4] == ("gh", "api", "-X", "POST") for a, _ in calls.calls)


def test_git_authenticates_with_the_current_installation_token(gh, tmp_path, monkeypatch):
    _, tokens, clock = gh
    home = tmp_path / "home"
    home.mkdir()
    personal = home / "personal-credentials"
    personal.write_text("https://personal-user:personal-secret-0000@github.com\n")
    (home / ".gitconfig").write_text(f"[credential]\n\thelper = store --file={personal}\n")
    monkeypatch.setenv("HOME", str(home))
    forge = GitHubForge("MariyaEA-Factory", "private", tokens)

    def fill():
        env = forge.git_env()
        assert env["GIT_AUTHOR_NAME"] == "larkspur-harness[bot]"
        assert not any(env["GH_TOKEN"] in v for k, v in env.items() if k.startswith("GIT_CONFIG"))
        return subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                              capture_output=True, text=True, env=env, check=True).stdout

    assert "username=x-access-token\npassword=ghs_installationtoken0001" in fill()
    clock["t"] += 3500
    filled = fill()
    assert "password=ghs_installationtoken0002" in filled and "personal" not in filled


def test_issued_tokens_are_secrets_for_the_pre_commit_scan(gh, tmp_path):
    _, tokens, _ = gh
    token = tokens.token()
    assert token in secret_values()
    (tmp_path / "leak.txt").write_text(f"oops {token}\n")
    assert scan(tmp_path, secret_values())


def test_pat_configuration_still_works(monkeypatch):
    monkeypatch.delenv("HARNESS_GH_APP_ID", raising=False)
    monkeypatch.setenv("HARNESS_FORGE", "github")
    monkeypatch.setenv("HARNESS_GH_OWNER", "harness-bot")
    monkeypatch.setenv("HARNESS_GH_TOKEN", "github_pat_test_0000000000")
    forge = forge_mod.forge_from_env(None)
    assert forge.app is None and forge.git_env()["GH_TOKEN"] == "github_pat_test_0000000000"


@pytest.mark.asyncio
async def test_a_failed_lookup_is_never_mistaken_for_missing_or_existing(gh, monkeypatch):
    """Regression (live check 2026-12-19): gh api prints GitHub's 404 body on
    stdout, which was read as "the repository exists", so it was never created."""
    _, tokens, _ = gh
    calls = FakeGh()
    monkeypatch.setattr(forge_mod, "run_status", calls)
    forge = GitHubForge("MariyaEA-Factory", "private", tokens)
    await forge.ensure_repo("fresh")
    assert "MariyaEA-Factory/fresh" in calls.repos  # 404 -> created
    calls.lookup = (1, '{"message":"Resource not accessible by integration","status":"403"}')
    with pytest.raises(ForgeError, match="HTTP 403"):
        await forge.ensure_repo("other")
    assert "MariyaEA-Factory/other" not in calls.repos  # 403 -> refused, not created
