import re

import pytest

from verified_delivery_harness.repository import (
    RepositoryManager,
)


def test_product_name(tmp_path):
    manager = RepositoryManager(root=tmp_path)

    assert manager.product_name(
        "product-123"
    ) == "trp2-product-123"


def test_invalid_product_name(tmp_path):
    manager = RepositoryManager(root=tmp_path)

    with pytest.raises(ValueError):
        manager.product_name("../invalid")


@pytest.mark.asyncio
async def test_prepare_repository(tmp_path):
    manager = RepositoryManager(root=tmp_path)

    path = await manager.prepare("product-test")

    assert path.exists()
    assert (path / ".git").exists()


@pytest.mark.asyncio
async def test_copy_and_verify(tmp_path):
    manager = RepositoryManager(root=tmp_path)

    path = await manager.prepare("product-test")

    manager.copy_application(path)

    from verified_delivery_harness.repository import source_digest

    assert source_digest(path / "src/verified_delivery_harness") == source_digest()
    result = await manager.verify(path)

    policy = result.splitlines()[1]
    assert re.fullmatch(r"\d+ passed in [\d.]+s", policy), policy
    assert int(policy.split()[0]) >= 23 and "failed" not in result