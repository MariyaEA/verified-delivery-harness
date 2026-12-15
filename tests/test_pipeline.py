import pytest

from verified_delivery_harness.pipeline import validate_change
from verified_delivery_harness.repository import RepositoryManager, source_digest


def test_change():
    request = "Nov 15 to Dec 31 45-day window, 10% credit bonus, $150 approval"
    validate_change(request, request)
    with pytest.raises(ValueError):
        validate_change(request, "policy v1")


@pytest.mark.asyncio
async def test_release_tree(tmp_path):
    manager = RepositoryManager(tmp_path)
    path = await manager.prepare("test")
    manager.copy_application(path)
    assert source_digest(path / "src/verified_delivery_harness") == source_digest()
    assert not (path / ".env").exists()
    assert (path / "uv.lock").is_file()


@pytest.mark.asyncio
async def test_release_commit_traceability(tmp_path, monkeypatch):
    manager = RepositoryManager(tmp_path)
    path = await manager.prepare("test")
    manager.copy_application(path)
    (path / "VERSION").write_text("1.0.0")
    (path / "VERIFICATION.txt").write_text("mock verification")
    original = manager.run
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.invalid")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.invalid")

    async def local(*args, cwd=None):
        if args[0] == "gh":
            return "PUBLIC"
        if args[1] == "push":
            return ""
        if args[1] == "ls-remote":
            return await original("git", "rev-parse", "HEAD", cwd=path)
        return await original(*args, cwd=cwd)

    manager.run = local
    release = await manager.publish(path, "test", "order-id", "run-id", "1.0.0")
    message = await original(
        "git", "log", "-1", "--format=%s", release["commit_sha"], cwd=path
    )
    assert all(k in message for k in ("order-id", "run-id", "#1", "#2"))
    files = await original("git", "ls-tree", "-r", "--name-only", "HEAD", cwd=path)
    assert "traffic.py" in files and "uv.lock" in files
    assert ".env" not in files and ".sqlite" not in files
