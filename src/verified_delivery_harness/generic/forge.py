"""Product repositories and issues under the harness's own identity.

LocalForge: a bare Git repository per product plus an issue list, for
rehearsals and tests (the "local test remote").
GitHubForge: ``gh api`` (REST) and ``git``, authenticated either by a GitHub
App installation token (minted and renewed by ``github_app.AppTokens``;
commits must carry the App's bot identity, which is verified) or by a
personal access token in HARNESS_GH_TOKEN. The token is passed to those
subprocesses only. World and Relay tokens are never given to Git.

Every commit carries trailers that tie it to its issues and run:
``Refs``, ``Order``, ``Run``, ``Mold-Version`` and ``Harness``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}$")


class ForgeError(Exception):
    pass


def identity_env():
    name = os.getenv("HARNESS_GIT_NAME", "Verified Delivery Harness")
    email = os.getenv("HARNESS_GIT_EMAIL", "harness@verified-delivery.invalid")
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR")}
    env.update(
        GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME=name, GIT_COMMITTER_EMAIL=email,
        GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1",
    )
    return env


async def run_status(*args, cwd=None, env=None):
    """(exit code, stdout). ``gh api`` prints GitHub's error body on stdout
    when a request fails, so callers must decide by the exit code."""
    process = await asyncio.create_subprocess_exec(
        *args, cwd=cwd, env=env or identity_env(),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _err = await process.communicate()
    return process.returncode, out.decode().strip()


def http_status(out):
    """The HTTP status in a ``gh api`` error body, if any (never the body itself)."""
    try:
        return str(json.loads(out).get("status", ""))
    except (ValueError, AttributeError):
        return ""


async def run(*args, cwd=None, env=None, check=True):
    code, out = await run_status(*args, cwd=cwd, env=env)
    if check and code != 0:
        # Never echo stderr: it can contain remote URLs with credentials.
        status = http_status(out) if args[0] == "gh" else ""
        raise ForgeError(f"{Path(args[0]).name} {args[1] if len(args) > 1 else ''} failed (exit {code})"
                         + (f" HTTP {status}" if status else ""))
    return out


def token_git_env(token_var="HARNESS_GH_TOKEN", token=None):
    """Git environment that authenticates with the harness token only.

    The user's global and system git configuration (and so any credential
    helper such as the keychain holding a personal login) is ignored. The
    token stays in the environment: never in a URL, argument or log.
    """
    env = identity_env() | {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "",  # reset any inherited helper
        "GIT_CONFIG_KEY_1": "credential.helper",
        "GIT_CONFIG_VALUE_1": f'!f() {{ echo username=x-access-token; echo "password=${token_var}"; }}; f',
        token_var: token if token is not None else os.environ.get(token_var, ""),
    }
    return env


def receipt(kind, repo, created, *, actor, auth="local", response=None):
    """What the forge did for a product repository, kept durably by the
    builder. Only fields the forge's own response states are copied; nothing
    is inferred. ``created`` is False when the repository already existed."""
    response = response or {}
    return {
        "forge": kind, "repository": repo, "created": bool(created),
        "observed_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "actor": actor, "auth": auth,
        "repository_id": response.get("id"), "created_at": response.get("created_at"),
        "visibility": response.get("visibility"), "owner": response.get("owner"),
    }


class LocalForge:
    kind = "local"

    def git_env(self):
        return identity_env()

    def __init__(self, root: Path, owner="harness"):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.owner = owner

    def url(self, name):
        return (self.root / f"{name}.git").as_uri()

    async def ensure_repo(self, name):
        if not NAME.match(name):
            raise ForgeError("invalid repository name")
        bare = self.root / f"{name}.git"
        created = not bare.exists()
        if created:
            await run("git", "init", "--bare", "-b", "main", str(bare))
        self.last_receipt = receipt(self.kind, f"{self.owner}/{name}", created,
                                    actor=identity_env()["GIT_AUTHOR_NAME"])
        return self.url(name)

    def _issues_path(self, name):
        return self.root / f"{name}.issues.json"

    def issues(self, name):
        path = self._issues_path(name)
        return json.loads(path.read_text()) if path.exists() else []

    async def ensure_issue(self, name, title, body):
        issues = self.issues(name)
        for issue in issues:
            if issue["title"] == title:
                return issue["number"]
        number = len(issues) + 1
        issues.append({"number": number, "title": title, "body": body, "author": identity_env()["GIT_AUTHOR_NAME"]})
        self._issues_path(name).write_text(json.dumps(issues, indent=2))
        return number

    async def remote_head(self, name):
        out = await run("git", "ls-remote", self.url(name), "refs/heads/main")
        return out.split()[0] if out else None


class GitHubForge:
    kind = "github"

    def __init__(self, owner, visibility="public", tokens=None):
        self.owner = owner
        self.visibility = visibility
        self.app = tokens  # github_app.AppTokens, or None for a personal access token
        self._static = None
        self._verified = False
        self._org = None
        if tokens is None:
            self._static = os.getenv("HARNESS_GH_TOKEN")
            if not self._static:
                raise ForgeError("HARNESS_GH_TOKEN (or a GitHub App configuration) is required for the GitHub forge")
            self._verified = True

    def _env_for(self, token):
        return token_git_env(token=token) | {"GH_TOKEN": token}

    def git_env(self):
        return self._env_for(self.app.token() if self.app else self._static)

    async def env(self):
        """Like git_env, but mints or renews an App token off the event loop."""
        if self.app is None:
            return self._env_for(self._static)
        from .github_app import AppAuthError
        try:
            return self._env_for(await asyncio.to_thread(self.app.token))
        except AppAuthError as exc:
            raise ForgeError(str(exc)) from exc

    def url(self, name):
        return f"https://github.com/{self.owner}/{name}"

    async def verify(self):
        """App mode: the installation belongs to the owner organization, covers
        repositories created later, and commits carry the App's bot identity."""
        if self._verified:
            return
        from .github_app import AppAuthError
        try:
            installation = await asyncio.to_thread(self.app.installation)
            name, email, _app = await asyncio.to_thread(self.app.bot_identity)
        except AppAuthError as exc:
            raise ForgeError(str(exc)) from exc
        account = installation.get("account") or {}
        if str(account.get("login", "")).casefold() != self.owner.casefold():
            raise ForgeError("GitHub App installation does not belong to HARNESS_GH_OWNER")
        if account.get("type") != "Organization":
            raise ForgeError("GitHub App publishing requires HARNESS_GH_OWNER to be an organization")
        if installation.get("repository_selection") != "all":
            raise ForgeError("GitHub App installation must cover all repositories (new products are created)")
        ident = identity_env()
        if (ident["GIT_AUTHOR_NAME"], ident["GIT_AUTHOR_EMAIL"]) != (name, email):
            raise ForgeError(f"Commit identity must be the App's bot: HARNESS_GIT_NAME={name} HARNESS_GIT_EMAIL={email}")
        self._org = True
        self._verified = True

    async def _is_org(self, env):
        if self._org is None:
            kind = await run("gh", "api", f"users/{self.owner}", "--jq", ".type", env=env)
            self._org = kind == "Organization"
        return self._org

    async def ensure_repo(self, name):
        if not NAME.match(name):
            raise ForgeError("invalid repository name")
        await self.verify()
        env = await self.env()
        repo = f"{self.owner}/{name}"
        code, out = await run_status("gh", "api", f"repos/{repo}", "--jq", ".full_name", env=env)
        if code == 0 and out.casefold() != repo.casefold():
            raise ForgeError("unexpected repository lookup result")
        if code != 0:
            if http_status(out) != "404":  # auth, rate limit or network: never mistaken for "missing"
                raise ForgeError(f"repository lookup failed (exit {code}) HTTP {http_status(out) or 'unknown'}")
            path = f"orgs/{self.owner}/repos" if await self._is_org(env) else "user/repos"
            made = await run("gh", "api", "-X", "POST", path, "-f", f"name={name}",
                             "-F", f"private={'true' if self.visibility == 'private' else 'false'}",
                             "--jq", "{full_name, id, created_at, visibility, owner: .owner.login}", env=env)
            if self.app is not None:
                self.app.invalidate()  # the next token certainly covers the new repository
            try:
                created = json.loads(made)
            except json.JSONDecodeError:
                created = {}
            self.last_receipt = receipt(self.kind, repo, True, actor=identity_env()["GIT_AUTHOR_NAME"],
                                        auth="github_app" if self.app is not None else "token", response=created)
        else:
            self.last_receipt = receipt(self.kind, repo, False, actor=identity_env()["GIT_AUTHOR_NAME"],
                                        auth="github_app" if self.app is not None else "token")
        return self.url(name) + ".git"

    async def ensure_issue(self, name, title, body):
        repo = f"{self.owner}/{name}"
        env = await self.env()
        listed = await run("gh", "api", "--paginate", f"repos/{repo}/issues?state=all&per_page=100",
                           "--jq", ".[] | select(.pull_request | not) | {number, title}", env=env)
        for line in listed.splitlines():
            issue = json.loads(line)
            if issue["title"] == title:
                return issue["number"]
        out = await run("gh", "api", "-X", "POST", f"repos/{repo}/issues", "-f", f"title={title}",
                        "-f", f"body={body}", "--jq", ".number", env=env)
        return int(out)

    def issues(self, name):
        return []

    async def remote_head(self, name):
        out = await run("git", "ls-remote", self.url(name), "refs/heads/main", env=await self.env())
        return out.split()[0] if out else None


def forge_from_env(root: Path):
    if os.getenv("HARNESS_FORGE", "local") == "github":
        tokens = None
        if os.getenv("HARNESS_GH_APP_ID"):
            from .github_app import AppAuthError, AppTokens
            try:
                tokens = AppTokens.from_env()
            except AppAuthError as exc:
                raise ForgeError(str(exc)) from exc
        return GitHubForge(os.environ["HARNESS_GH_OWNER"], os.getenv("HARNESS_REPO_VISIBILITY", "public"), tokens)
    return LocalForge(Path(os.getenv("HARNESS_LOCAL_FORGE", root)))


def trailers(issues, order_id, run_id, version, harness):
    refs = ", ".join(f"#{n}" for n in issues)
    return (
        f"\n\nRefs: {refs}\nOrder: {order_id}\nRun: {run_id}\n"
        f"Mold-Version: {version}\nHarness: {harness}\n"
    )


TRAILER = re.compile(r"^(Refs|Order|Run|Mold-Version|Harness): (.+)$", re.MULTILINE)


def parse_trailers(message):
    return dict(TRAILER.findall(message))
