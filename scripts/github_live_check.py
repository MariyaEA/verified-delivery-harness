"""Live publishing check: the production GitHub forge creates one harmless
private test repository, opens an issue, pushes a commit with the harness
trailers and confirms on GitHub that the repository, issue and commit are
attributed to the App's bot.

Writes to GitHub, so it needs --i-authorize-github-writes. It never contacts
the World, Relay or a model provider, and never prints a token. The test
repository is kept (its URL is printed) unless --delete is given.

Usage:
  uv run python scripts/github_live_check.py --i-authorize-github-writes [--delete]
Exit code 0 only if every check passed.
"""

import argparse
import asyncio
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv

from verified_delivery_harness.generic.forge import (
    ForgeError,
    forge_from_env,
    identity_env,
    run,
    trailers,
)
from verified_delivery_harness.generic.github_app import HEADERS

FAILED = []


def report(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAILED.append(name)


def api(forge, method, path):
    token = forge.app.token() if forge.app else os.environ["HARNESS_GH_TOKEN"]
    base = os.getenv("HARNESS_GH_API_URL", "https://api.github.com").rstrip("/")
    response = httpx.request(method, base + path, headers=HEADERS | {"Authorization": f"Bearer {token}"}, timeout=20)
    return response.status_code, (response.json() if response.content else {})


async def main(options):
    os.environ["HARNESS_REPO_VISIBILITY"] = "private"
    with tempfile.TemporaryDirectory() as scratch:
        forge = forge_from_env(Path(scratch))
        if forge.kind != "github":
            sys.exit("HARNESS_FORGE=github is required")
        if forge.app is None and not options.allow_pat:
            sys.exit("GitHub App mode expected (HARNESS_GH_APP_ID); pass --allow-pat to check a PAT instead")
        owner = forge.owner
        name = "vdh-publish-check-" + datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        bot = identity_env()["GIT_AUTHOR_NAME"]
        try:
            url = await forge.ensure_repo(name)
            report("identity and installation verified, repository created", True, f"{owner}/{name}")
            issue = await forge.ensure_issue(name, "Publishing check",
                                             "Harmless check by the verified delivery harness. Safe to delete.")
            report("issue created", True, f"#{issue}")
            path = Path(scratch) / name
            await run("git", "clone", "-q", url, str(path), env=forge.git_env())
            await run("git", "checkout", "-q", "-B", "main", cwd=path)
            (path / "README.md").write_text("# Publishing check\n\nCreated by the verified delivery harness.\n")
            await run("git", "add", "README.md", cwd=path)
            await run("git", "commit", "-q", "-m", "Publishing check" + trailers(
                [issue], "publish-check", "publish-check", "0.0.0", "verified-delivery-harness@publish-check"), cwd=path)
            sha = await run("git", "rev-parse", "HEAD", cwd=path)
            await run("git", "push", "-q", "origin", "main", cwd=path, env=forge.git_env())
            report("commit pushed and remote head matches", await forge.remote_head(name) == sha, sha[:12])
        except ForgeError as exc:
            report("publishing", False, str(exc))
            return
        code, repo = api(forge, "GET", f"/repos/{owner}/{name}")
        report("repository is private and owned by HARNESS_GH_OWNER",
               code == 200 and repo.get("private") is True and repo["owner"]["login"].casefold() == owner.casefold())
        code, found = api(forge, "GET", f"/repos/{owner}/{name}/issues/{issue}")
        report("issue author is the bot", code == 200 and found["user"]["login"] == bot, found.get("user", {}).get("login"))
        code, commit = api(forge, "GET", f"/repos/{owner}/{name}/commits/{sha}")
        author = (commit.get("author") or {}).get("login")
        committer = (commit.get("committer") or {}).get("login")
        report("commit author and committer are the bot", code == 200 and author == committer == bot,
               f"author {author}, committer {committer}")
        report("commit carries the issue trailer", f"Refs: #{issue}" in commit.get("commit", {}).get("message", ""))
        if options.delete:
            code, _ = api(forge, "DELETE", f"/repos/{owner}/{name}")
            report("test repository deleted", code == 204, str(code))
        else:
            print(f"kept: https://github.com/{owner}/{name} (delete it on GitHub when done)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--i-authorize-github-writes", action="store_true")
    parser.add_argument("--delete", action="store_true", help="delete the test repository afterwards")
    parser.add_argument("--allow-pat", action="store_true")
    opts = parser.parse_args()
    if not opts.i_authorize_github_writes:
        parser.error("this check creates a repository, an issue and a commit: pass --i-authorize-github-writes")
    load_dotenv()
    asyncio.run(main(opts))
    sys.exit(1 if FAILED else 0)
