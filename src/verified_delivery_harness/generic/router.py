"""One delivery entry point for both processors.

Products released by the generic pipeline (registered in gx_releases) are
served by GenericTraffic; any other product by the retained Halden
Traffic. Both share the durable inbox, so each only schedules its own
products' jobs, and restart recovery runs once.
"""

from __future__ import annotations

import asyncio

from ..traffic import Traffic
from .traffic import GenericTraffic


class TrafficRouter:
    def __init__(self, storage, halden=None, generic=None):
        self.storage = storage
        self.generic = generic or GenericTraffic(storage)
        self.halden = halden or Traffic(storage)
        self.halden.owns = lambda product: not self.generic.is_generic(product)
        self.generic.owns = self.generic.is_generic
        self.deployment = self.halden.deployment

    def pick(self, product):
        return self.generic if self.generic.is_generic(product) else self.halden

    async def deliver(self, product_id, request_id, kind, virtual_now, payload, **kw):
        return await self.pick(product_id).deliver(product_id, request_id, kind, virtual_now, payload, **kw)

    def enqueue(self, product, rid, kind, now, payload):
        return self.pick(product).enqueue(product, rid, kind, now, payload)

    def recover(self):
        # The lease reset runs once for the shared inbox, then each
        # processor schedules its own due jobs.
        self.halden.recover()
        self.generic.schedule_due()

    async def scheduler(self):
        await asyncio.gather(self.halden.scheduler(), self.generic.scheduler())
