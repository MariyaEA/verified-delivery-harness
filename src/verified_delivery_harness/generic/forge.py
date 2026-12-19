"""Product repositories and issues under the harness's own identity.

LocalForge: a bare Git repository per product plus an issue list, for
rehearsals and tests (the "local test remote").
GitHubForge: ``gh`` and ``git`` with HARNESS_GH_TOKEN passed as GH_TOKEN to
those subprocesses only. World and Relay tokens are never given to Git.

Every commit carries trailers that tie it to its issues and run:
``Refs``, ``Order``, ``Run``, ``Mold-Version`` and ``Harness``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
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


async def run(*args, cwd=None, env=None, check=True):
    process = await asyncio.create_subprocess_exec(
        *args, cwd=cwd, env=env or identity_env(),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _err = await process.communicate()
    if check and process.returncode != 0:
        # Never echo stderr: it can contain remote URLs with credentials.
        raise ForgeError(f"{Path(args[0]).name} {args[1] if len(args) > 1 else ''} failed (exit {process.returncode})")
    return out.decode().strip()


def token_git_env(token_var="HARNESS_GH_TOKEN"):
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
        token_var: os.environ.get(token_var, ""),
    }
    return env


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
        if not bare.exists():
            await run("git", "init", "--bare", "-b", "main", str(bare))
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

    def __init__(self, owner, visibility="public"):
        self.owner = owner
        self.visibility = visibility
        token = os.getenv("HARNESS_GH_TOKEN")
        if not token:
            raise ForgeError("HARNESS_GH_TOKEN is required for the GitHub forge")
        self.env = token_git_env() | {"GH_TOKEN": token}

    def git_env(self):
        return self.env

    def url(self, name):
        return f"https://github.com/{self.owner}/{name}"

    async def ensure_repo(self, name):
        if not NAME.match(name):
            raise ForgeError("invalid repository name")
        repo = f"{self.owner}/{name}"
        if await run("gh", "repo", "view", repo, "--json", "name", env=self.env, check=False) == "":
            await run("gh", "repo", "create", repo, f"--{self.visibility}", env=self.env)
        return self.url(name) + ".git"

    async def ensure_issue(self, name, title, body):
        repo = f"{self.owner}/{name}"
        listed = json.loads(
            await run("gh", "issue", "list", "-R", repo, "--state", "all", "--json", "number,title",
                      "--limit", "200", env=self.env) or "[]"
        )
        for issue in listed:
            if issue["title"] == title:
                return issue["number"]
        out = await run("gh", "issue", "create", "-R", repo, "--title", title, "--body", body, env=self.env)
        return int(out.rstrip("/").rsplit("/", 1)[-1])

    def issues(self, name):
        return []

    async def remote_head(self, name):
        out = await run("git", "ls-remote", self.url(name), "refs/heads/main", env=self.env)
        return out.split()[0] if out else None


def forge_from_env(root: Path):
    if os.getenv("HARNESS_FORGE", "local") == "github":
        return GitHubForge(os.environ["HARNESS_GH_OWNER"], os.getenv("HARNESS_REPO_VISIBILITY", "public"))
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
