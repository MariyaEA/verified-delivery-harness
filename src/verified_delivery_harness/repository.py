import asyncio
import re
import shutil
from pathlib import Path


class RepositoryManager:
    def __init__(self, root="products", owner="MariyaEA"):
        self.root = Path(root).resolve()
        self.owner = owner
        self.root.mkdir(parents=True, exist_ok=True)

    async def run(self, *args, cwd=None):
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            raise RuntimeError(
                f"Command failed: {args[0]} "
                f"(exit {process.returncode})"
            )

        return stdout.decode().strip()

    def product_name(self, product_id):
        if not re.fullmatch(
            r"[a-zA-Z0-9-]{1,80}", product_id
        ):
            raise ValueError("Invalid product ID")

        return f"trp2-{product_id}"

    async def prepare(self, product_id):
        name = self.product_name(product_id)
        path = self.root / name

        path.mkdir(exist_ok=True)

        if not (path / ".git").exists():
            await self.run(
                "git", "init", "-b", "main",
                cwd=path,
            )

        return path

    def copy_application(self, path):
        source = Path(__file__).resolve().parent

        package = path / "verified_delivery_harness"
        package.mkdir(exist_ok=True)

        (package / "__init__.py").touch()

        for filename in ("halden.py", "mold.py"):
            shutil.copy2(
                source / filename,
                package / filename,
            )

        tests = path / "tests"
        tests.mkdir(exist_ok=True)

        shutil.copy2(
            Path("tests/test_halden.py").resolve(),
            tests / "test_halden.py",
        )

        (path / ".gitignore").write_text(
            "__pycache__/\n"
            ".pytest_cache/\n"
            ".venv/\n"
            ".env\n"
        )

        (path / "README.md").write_text(
            "# Halden Trail\n\n"
            "Interim return policy engine.\n\n"
            "Run verification with:\n\n"
            "`python -m pytest -q`\n"
        )

    async def verify(self, path):
        import sys

        return await self.run(
            sys.executable,
            "-m",
            "pytest",
            "-q",
            cwd=path,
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

        await self.run("git", "add", ".", cwd=path)

        await self.run(
            "git",
            "commit",
            "--allow-empty",
            "-m",
            f"release {version}: order {order_id}, run {run_id}",
            cwd=path,
        )

        try:
            await self.run(
                "gh", "repo", "view", full_name
            )
        except RuntimeError:
            await self.run(
                "gh",
                "repo",
                "create",
                full_name,
                "--private",
            )

        repo_url = f"https://github.com/{full_name}"

        remotes = await self.run(
            "git", "remote", cwd=path
        )

        if "origin" not in remotes.splitlines():
            await self.run(
                "git",
                "remote",
                "add",
                "origin",
                repo_url + ".git",
                cwd=path,
            )

        await self.run(
            "git",
            "push",
            "-u",
            "origin",
            "main",
            cwd=path,
        )

        commit_sha = await self.run(
            "git", "rev-parse", "HEAD", cwd=path
        )

        return {
            "product_id": product_id,
            "version": version,
            "repo_url": repo_url,
            "commit_sha": commit_sha,
            "notes": "Interim Halden policy engine",
        }