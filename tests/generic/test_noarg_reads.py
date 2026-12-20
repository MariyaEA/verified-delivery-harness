"""A documented tool without arguments (attempt four: kitchen_get_cutoffs) is
answered by its single fixture entry in both test Worlds; with arguments, or
with several entries, an unknown key is still not_found."""
import pytest

from verified_delivery_harness.productkit.fakeworld import FakeWorld


@pytest.mark.asyncio
async def test_fake_world_noarg_read():
    w = FakeWorld({"kitchen_get_cutoffs": {"all": {"tz": "Europe/Dublin"}},
                   "orders_get": {"O-1": {"x": 1}, "O-2": {"x": 2}}})
    assert (await w.read("kitchen_get_cutoffs", {}))["data"] == {"tz": "Europe/Dublin"}
    assert (await w.read("kitchen_get_cutoffs", {"day": "Mon"}))["ok"] is False
    assert (await w.read("orders_get", {}))["ok"] is False


def test_explicit_null_test_of_absent_data():
    from verified_delivery_harness.productkit import expr
    env = {"reads": {"order": None, "ticket": {"status": "open"}}}
    assert expr.evaluate("reads.order.delivered_at != null", env) is False
    assert expr.evaluate("reads.order.delivered_at == null", env) is True
    assert expr.evaluate("reads.ticket.created_at is None", env) is True
    with pytest.raises(expr.ExprError):  # any other use of absent data still raises
        expr.evaluate("reads.order.delivered_at > 3", env)
