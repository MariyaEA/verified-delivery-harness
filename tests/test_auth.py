
import hashlib
import hmac
import time

from verified_delivery_harness.auth import (
    verify_bearer_token,
    verify_signature,
)


SECRET = "test-secret"
BODY = b'{"order_id":"order-001"}'


def make_signature(body, timestamp):
    payload = str(timestamp).encode() + b"." + body

    signature = hmac.new(
        SECRET.encode(),
        payload,
        hashlib.sha256,
    ).hexdigest()

    return f"t={timestamp},v1={signature}"


def test_valid_bearer_token():
    assert verify_bearer_token("Bearer test-secret", SECRET)


def test_invalid_bearer_token():
    assert not verify_bearer_token("Bearer wrong", SECRET)


def test_missing_bearer_token():
    assert not verify_bearer_token("", SECRET)


def test_valid_signature():
    header = make_signature(BODY, int(time.time()))
    assert verify_signature(SECRET, BODY, header)


def test_modified_body():
    header = make_signature(BODY, int(time.time()))

    assert not verify_signature(
        SECRET,
        b'{"order_id":"modified"}',
        header,
    )


def test_expired_signature():
    header = make_signature(BODY, int(time.time()) - 600)
    assert not verify_signature(SECRET, BODY, header)


def test_malformed_signature():
    assert not verify_signature(SECRET, BODY, "invalid")
