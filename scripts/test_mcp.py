
import hashlib
import hmac
import json
import os
import time

import httpx
from dotenv import load_dotenv

load_dotenv()

secret = os.environ["SIMHOURS_REGISTRATION_SECRET"]

body = json.dumps({
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
        "name": "describe",
        "arguments": {},
    },
}).encode()

timestamp = str(int(time.time()))

signature = hmac.new(
    secret.encode(),
    timestamp.encode() + b"." + body,
    hashlib.sha256,
).hexdigest()

headers = {
    "Authorization": f"Bearer {secret}",
    "X-SimHours-Signature": f"t={timestamp},v1={signature}",
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}

response = httpx.post(
    "http://127.0.0.1:8000/mcp",
    content=body,
    headers=headers,
    timeout=10,
)

print("Status:", response.status_code)
print(json.dumps(response.json(), indent=2))

response.raise_for_status()

result = response.json()["result"]

assert result["isError"] is False
assert result["structuredContent"]["contract_version"] == "1"

print("Authenticated describe test passed")

