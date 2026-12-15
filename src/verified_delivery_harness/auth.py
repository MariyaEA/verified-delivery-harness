
import hashlib
import hmac
import time


def verify_signature(
    secret: str,
    body: bytes,
    signature_header: str,
    max_age_seconds: int = 300,
) -> bool:
    """Verify the timestamp and HMAC signature."""

    try:
        parts = dict(
            part.strip().split("=", 1)
            for part in signature_header.split(",")
        )

        timestamp = parts["t"]
        received_signature = parts["v1"]

        if abs(time.time() - int(timestamp)) > max_age_seconds:
            return False

        signed_payload = timestamp.encode() + b"." + body

        expected_signature = hmac.new(
            secret.encode(),
            signed_payload,
            hashlib.sha256,
        ).hexdigest()

        return hmac.compare_digest(
            expected_signature,
            received_signature,
        )

    except (ValueError, KeyError):
        return False


def verify_bearer_token(
    authorization: str,
    secret: str,
) -> bool:
    """Verify the authorization header."""

    if not secret or not authorization.startswith("Bearer "):
        return False

    received_token = authorization[7:]

    return hmac.compare_digest(
        received_token.encode(),
        secret.encode(),
    )
