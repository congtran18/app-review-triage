"""Bearer-token check for the write endpoint. Compares in constant time, so the token cannot be probed byte by byte."""

import hmac


def is_authorized(authorization_header: str | None, token: str | None) -> bool:
    if not token:
        return False  # no token configured means the endpoint is closed
    expected = f"Bearer {token}"
    return hmac.compare_digest((authorization_header or "").encode(), expected.encode())
