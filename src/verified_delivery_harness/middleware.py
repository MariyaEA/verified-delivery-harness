
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from verified_delivery_harness.auth import (
    verify_bearer_token,
    verify_signature,
)


class SimHoursAuthMiddleware:
    def __init__(
        self,
        app,
        secret: str,
        max_age_seconds: int = 300,
    ):
        self.app = app
        self.secret = secret
        self.max_age_seconds = max_age_seconds

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)

        authorization = headers.get("authorization", "")
        signature = headers.get("x-simhours-signature", "")

        if not verify_bearer_token(
            authorization, self.secret
        ):
            response = JSONResponse(
                {"error": "Unauthorized"},
                status_code=401,
            )
            await response(scope, receive, send)
            return

        chunks = []
        total_size = 0

        while True:
            message = await receive()

            if message["type"] == "http.disconnect":
                return

            chunk = message.get("body", b"")
            total_size += len(chunk)

            if total_size > 4 * 1024 * 1024:
                response = JSONResponse(
                    {"error": "Request too large"},
                    status_code=413,
                )
                await response(scope, receive, send)
                return

            chunks.append(chunk)

            if not message.get("more_body", False):
                break

        body = b"".join(chunks)

        if not verify_signature(
            self.secret,
            body,
            signature,
            self.max_age_seconds,
        ):
            response = JSONResponse(
                {"error": "Invalid signature"},
                status_code=401,
            )
            await response(scope, receive, send)
            return

        body_sent = False

        async def replay_body():
            nonlocal body_sent

            if not body_sent:
                body_sent = True
                return {
                    "type": "http.request",
                    "body": body,
                    "more_body": False,
                }

            return await receive()

        await self.app(scope, replay_body, send)
