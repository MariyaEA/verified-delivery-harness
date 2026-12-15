from decimal import Decimal, ROUND_HALF_UP

from verified_delivery_harness.services import (
    WorldServices,
    idempotency_key,
)
from verified_delivery_harness.world_client import WorldClient


def to_minor_units(amount):
    return int(
        (Decimal(str(amount)) * 100).quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP,
        )
    )


def from_minor_units(amount):
    return Decimal(str(amount)) / Decimal("100")


class HaldenServices:
    def __init__(self, product_id, world):
        self.product_id = product_id

        self.client = WorldClient(
            mcp_url=world["mcp_url"],
            token=world["app_token"],
        )

        self.services = WorldServices(self.client)

    async def initialize(self):
        await self.services.initialize()

    async def read(self, name, arguments=None):
        return await self.services.execute(
            name,
            arguments or {},
        )

    async def write(
        self,
        name,
        arguments,
        operation_id,
    ):
        key = idempotency_key(
            self.product_id,
            operation_id,
            name,
        )

        return await self.services.execute(
            name,
            arguments,
            mutation=True,
            operation_key=key,
        )

    # HELP DESK

    async def get_ticket(self, ticket_id):
        return await self.read(
            "helpdesk_get_ticket",
            {"ticket_id": ticket_id},
        )

    async def customer_returns(
        self,
        customer,
        days=90,
    ):
        return await self.read(
            "helpdesk_customer_returns",
            {
                "customer": customer,
                "days": days,
            },
        )

    async def reply(
        self,
        ticket_id,
        text,
        operation_id,
    ):
        return await self.write(
            "helpdesk_reply",
            {
                "ticket_id": ticket_id,
                "text": text,
            },
            operation_id,
        )

    async def note(
        self,
        ticket_id,
        text,
        operation_id,
    ):
        return await self.write(
            "helpdesk_note",
            {
                "ticket_id": ticket_id,
                "text": text,
            },
            operation_id,
        )

    async def set_status(
        self,
        ticket_id,
        status,
        operation_id,
    ):
        if status not in (
            "open",
            "waiting_on_customer",
            "with_person",
            "solved",
        ):
            raise ValueError("Invalid ticket status")

        return await self.write(
            "helpdesk_set_ticket_status",
            {
                "ticket_id": ticket_id,
                "status": status,
            },
            operation_id,
        )

    # PAYMENTS

    async def get_order(self, order_id):
        return await self.read(
            "payments_get_order",
            {"order_id": order_id},
        )

    async def find_orders(self, query):
        return await self.read(
            "payments_find_orders",
            {"query": query},
        )

    async def refund(
        self,
        order_id,
        line_id,
        amount,
        reason,
        operation_id,
    ):
        amount_minor = to_minor_units(amount)

        if amount_minor <= 0:
            raise ValueError(
                "Refund amount must be positive"
            )

        return await self.write(
            "payments_refund_line",
            {
                "order_id": order_id,
                "line_id": line_id,
                "amount": amount_minor,
                "reason": reason,
            },
            operation_id,
        )

    async def credit(
        self,
        order_id,
        line_id,
        customer,
        amount,
        reason,
        operation_id,
    ):
        amount_minor = to_minor_units(amount)

        if amount_minor <= 0:
            raise ValueError(
                "Credit amount must be positive"
            )

        return await self.write(
            "payments_credit_line",
            {
                "order_id": order_id,
                "line_id": line_id,
                "customer": customer,
                "amount": amount_minor,
                "reason": reason,
            },
            operation_id,
        )

    async def replacement(
        self,
        order_id,
        line_id,
        operation_id,
    ):
        return await self.write(
            "payments_replacement",
            {
                "order_id": order_id,
                "line_id": line_id,
            },
            operation_id,
        )

    async def exchange(
        self,
        order_id,
        line_id,
        sku,
        operation_id,
    ):
        return await self.write(
            "payments_exchange",
            {
                "order_id": order_id,
                "line_id": line_id,
                "sku": sku,
            },
            operation_id,
        )

    async def label(
        self,
        order_id,
        line_id,
        free,
        operation_id,
    ):
        return await self.write(
            "payments_label",
            {
                "order_id": order_id,
                "line_id": line_id,
                "free": free,
            },
            operation_id,
        )

    # POLICY PAGES

    async def list_policies(self):
        return await self.read("policy_list")

    async def read_policy(self, page_id):
        return await self.read(
            "policy_read",
            {"page_id": page_id},
        )

    # TEAM CHAT

    async def request_approval(
        self,
        subject,
        amount,
        reason,
        operation_id,
    ):
        return await self.write(
            "teamchat_request_approval",
            {
                "subject": subject,
                "amount": to_minor_units(amount),
                "reason": reason,
                "channel": "refund-approvals",
            },
            operation_id,
        )

    async def get_approval(self, approval_id):
        return await self.read(
            "teamchat_get_approval",
            {"approval_id": approval_id},
        )

    async def post(
        self,
        channel,
        text,
        operation_id,
    ):
        return await self.write(
            "teamchat_post",
            {
                "channel": channel,
                "text": text,
            },
            operation_id,
        )