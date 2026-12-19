import asyncio
import hashlib
import os
import re
import shutil
import sys
from pathlib import Path


def source_digest(directory=None):
    root = directory or Path(__file__).resolve().parent
    digest = hashlib.sha256()
    # Subpackages (generic/, productkit/) are part of the running harness.
    for file in sorted(root.rglob("*.py")):
        if "__pycache__" in file.parts:
            continue
        digest.update(file.relative_to(root).as_posix().encode())
        digest.update(file.read_bytes())
    return digest.hexdigest()


class RepositoryManager:
    def __init__(self, root="products", owner="MariyaEA"):
        self.root = Path(root).resolve()
        self.owner = owner
        self.root.mkdir(parents=True, exist_ok=True)

    async def run(self, *args, cwd=None):
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            env={**os.environ, "PYTHONPATH": str(Path(cwd or ".").resolve() / "src")},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout, _stderr = await process.communicate()

        if process.returncode != 0:
            raise RuntimeError(f"Command failed: {args[0]} (exit {process.returncode})")

        return stdout.decode().strip()

    def product_name(self, product_id):
        if not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", product_id):
            raise ValueError("Invalid product ID")

        return f"trp2-{product_id}"

    async def prepare(self, product_id):
        name = self.product_name(product_id)
        path = self.root / name

        path.mkdir(exist_ok=True)

        if not (path / ".git").exists():
            await self.run(
                "git",
                "init",
                "-b",
                "main",
                cwd=path,
            )

        return path

    def copy_application(self, path):
        source = Path(__file__).resolve().parent

        root = source.parents[1]
        files = [
            *(f for f in source.rglob("*.py") if "__pycache__" not in f.parts),
            *(root / "tests").glob("test_*.py"),
        ]
        files.extend(
            root / name
            for name in (
                "pyproject.toml",
                "uv.lock",
                "README.md",
                "DESIGN.md",
                "scripts/start_halden_acceptance.py",
                "scripts/monitor_halden.py",
                "scripts/build_halden.py",
            )
        )
        for file in files:
            target = path / file.relative_to(root)
            target.parent.mkdir(exist_ok=True, parents=True)
            if file.is_symlink() or not target.resolve().is_relative_to(path.resolve()):
                raise ValueError("Unsafe source")
            shutil.copy2(file, target)
        (path / ".gitignore").write_text(
            ".env*\ndata/\n*.sqlite*\n.venv/\n__pycache__/\n.pytest_cache/\nproducts/\nledger/\ndeliveries/\n"
        )

    async def verify(self, path):
        policy = await self.run(
            sys.executable, "-m", "pytest", "-q", "tests/test_halden.py", cwd=path
        )
        integration = await self.run(
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--ignore=tests/test_halden.py",
            "--ignore=tests/test_repository.py",
            cwd=path,
        )
        return policy + "\n" + integration

    async def provision(self, product_id):
        repo = f"{self.owner}/{self.product_name(product_id)}"
        try:
            await self.run("gh", "repo", "view", repo, "--json", "name")
        except RuntimeError:
            await self.run("gh", "repo", "create", repo, "--public")
            for title in (
                "Verify policy and repeat-safe financial execution",
                "Verify Relay recovery and policy changeover",
            ):
                await self.run(
                    "gh",
                    "issue",
                    "create",
                    "-R",
                    repo,
                    "--title",
                    title,
                    "--body",
                    "Track implementation and verification in the product release.",
                )

    async def publish(
        self,
        path,
        product_id,
        order_id,
        run_id,
        version,
    ):
        name = self.product_name(product_id)
        full_name = f"{self.owner}/{name}"

        repo_url = f"https://github.com/{full_name}"
        if (
            await self.run(
                "gh",
                "repo",
                "view",
                full_name,
                "--json",
                "visibility",
                "--jq",
                ".visibility",
            )
            != "PUBLIC"
        ):
            raise ValueError("Evaluator access unavailable")
        if not await self.run("git", "remote", cwd=path):
            await self.run(
                "git", "remote", "add", "origin", repo_url + ".git", cwd=path
            )
        if (
            await self.run("git", "remote", "get-url", "--push", "origin", cwd=path)
            != repo_url + ".git"
        ):
            raise ValueError("Unexpected remote")
        await self.run(
            "git",
            "add",
            "--",
            "src/verified_delivery_harness/*.py",
            "tests/test_*.py",
            "scripts/*.py",
            "VERSION",
            "VERIFICATION.txt",
            ".gitignore",
            "README.md",
            "DESIGN.md",
            "pyproject.toml",
            "uv.lock",
            cwd=path,
        )
        if await self.run("git", "diff", "--cached", "--name-only", cwd=path):
            await self.run(
                "git",
                "commit",
                "-m",
                f"Release {version} for order {order_id}, run {run_id} (#1, #2)",
                cwd=path,
            )
        await self.run("git", "push", "-u", "origin", "main", cwd=path)
        commit_sha = await self.run("git", "rev-parse", "HEAD", cwd=path)
        if (await self.run("git", "ls-remote", repo_url, "refs/heads/main")).split()[
            0
        ] != commit_sha:
            raise ValueError("Release not published")

        return {
            "product_id": product_id,
            "version": version,
            "repo_url": repo_url,
            "commit_sha": commit_sha,
            "notes": "Halden source "
            + source_digest(path / "src/verified_delivery_harness"),
        }
