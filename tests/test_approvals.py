import pytest

from verified_delivery_harness.approvals import ApprovalStore
from verified_delivery_harness.storage import Storage


@pytest.fixture
def store(tmp_path):
    return ApprovalStore(
        Storage(str(tmp_path / "test.sqlite3"))
    )


def test_save_approval(store):
    store.save("product-1", "approval-1", {
        "amount": "412.00",
        "action": "refund",
    })

    result = store.get("product-1", "approval-1")

    assert result["state"] == "pending"
    assert result["decision"]["amount"] == "412.00"


def test_duplicate_approval(store):
    store.save("product-1", "approval-1", {
        "amount": "412.00"
    })

    store.save("product-1", "approval-1", {
        "amount": "999.00"
    })

    result = store.get("product-1", "approval-1")

    assert result["decision"]["amount"] == "412.00"


def test_claim_only_once(store):
    store.save("product-1", "approval-1", {})

    assert store.claim("product-1", "approval-1")
    assert not store.claim("product-1", "approval-1")


def test_completed_approval(store):
    store.save("product-1", "approval-1", {})
    store.claim("product-1", "approval-1")
    store.complete("product-1", "approval-1", True)

    result = store.get("product-1", "approval-1")

    assert result["state"] == "completed"
    assert not store.claim("product-1", "approval-1")


def test_denied_approval(store):
    store.save("product-1", "approval-1", {})
    store.claim("product-1", "approval-1")
    store.complete("product-1", "approval-1", False)

    result = store.get("product-1", "approval-1")

    assert result["state"] == "denied"
    assert not store.claim("product-1", "approval-1")


def test_unknown_approval(store):
    assert store.get("product-1", "unknown") is None
    assert not store.claim("product-1", "unknown")