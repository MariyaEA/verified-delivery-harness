
from pydantic import BaseModel


class DescribeResponse(BaseModel):
    contract_version: str
    name: str
    version: str
    repo_url: str
    harnesses: list[str]
    models: list[str]
