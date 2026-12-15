
from typing import Literal

from pydantic import BaseModel


OrderKind = Literal["new_product", "change"]

OrderState = Literal[
    "queued",
    "discovering",
    "building",
    "testing",
    "deploying",
    "live",
    "failed",
]

DeliveryStatus = Literal[
    "handled",
    "deferred",
    "rejected",
]


class DescribeResponse(BaseModel):
    contract_version: str
    name: str
    version: str
    repo_url: str
    harnesses: list[str]
    models: list[str]


class WorldConfig(BaseModel):
    mcp_url: str
    factory_token: str
    app_token: str
    expires_at: str


class SubmitOrderResponse(BaseModel):
    accepted: bool
    product_id: str
    message: str


class Release(BaseModel):
    product_id: str
    version: str
    repo_url: str
    commit_sha: str
    image_digest: str | None = None
    notes: str = ""


class OrderStatusResponse(BaseModel):
    state: OrderState
    stage: str
    note: str
    release: Release | None = None


class DeliveryResponse(BaseModel):
    request_id: str
    status: DeliveryStatus
    served_by_version: str
    summary: str
