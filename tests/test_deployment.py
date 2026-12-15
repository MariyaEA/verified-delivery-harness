import pytest

from verified_delivery_harness.deployment import (
    DeploymentManager,
)
from verified_delivery_harness.storage import Storage


@pytest.fixture
def manager(tmp_path):
    storage = Storage(
        str(tmp_path / "test.sqlite3")
    )

    return DeploymentManager(storage)


def release(version="1.0.0"):
    return {
        "product_id": "product-1",
        "version": version,
        "repo_url": "https://example.invalid/product",
        "commit_sha": "test-commit-" + version,
    }


def test_no_release(manager):
    assert manager.active_release("product-1") is None


def test_activate_release(manager):
    manager.activate(release())

    active = manager.active_release("product-1")

    assert active["version"] == "1.0.0"


def test_version_switch(manager):
    manager.activate(release("1.0.0"))
    manager.activate(release("2.0.0"))

    active = manager.active_release("product-1")

    assert active["version"] == "2.0.0"

    old = manager.get_release(
        "product-1", "1.0.0"
    )

    assert old is not None


def test_duplicate_activation(manager):
    manager.activate(release())
    manager.activate(release())

    assert manager.active_release(
        "product-1"
    ) == release()


def test_immutable_release(manager):
    manager.activate(release())

    changed = release()
    changed["commit_sha"] = "different"

    with pytest.raises(ValueError):
        manager.activate(changed)


def test_missing_commit(manager):
    invalid = release()
    invalid["commit_sha"] = ""

    with pytest.raises(ValueError):
        manager.activate(invalid)