"""HMAC-SHA256 signature helpers for webhooks.

The sender computes HMAC(secret, raw_body) and sends it as
`X-Signature: sha256=<hex>`. We recompute it over the *raw* bytes and compare in
constant time, so only someone who knows the shared secret can send events.
"""

import hashlib
import hmac


def sign_payload(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(secret: str, body: bytes, header_value: str | None) -> bool:
    if not header_value:
        return False
    expected = sign_payload(secret, body)
    return hmac.compare_digest(expected, header_value.strip())
