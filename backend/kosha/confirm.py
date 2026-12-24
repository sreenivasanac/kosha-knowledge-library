"""Confirm tokens: a big or lasting change is shown first, and applied only with
the token that was issued for exactly that change."""
import hashlib
import hmac
import time

from kosha.config import CONFIRM_TTL_S, get_settings


def digest_of(*parts) -> str:
    """What a confirm token is bound to: the write as written and the exact set."""
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()


def _sign(user_id: int, digest: str, expires: int) -> str:
    key = get_settings().kosha_secret_key.encode()
    return hmac.new(key, f"{user_id}|{digest}|{expires}".encode(), hashlib.sha256).hexdigest()[:20]


def confirm_token(user_id: int, digest: str) -> str:
    """Stateless: the expiry in the clear, signed together with the user and the digest."""
    expires = int(time.time()) + CONFIRM_TTL_S
    return f"c_{expires:x}_{_sign(user_id, digest, expires)}"


def confirm_ok(user_id: int, digest: str, token: str | None) -> bool:
    try:
        _, expires, signature = (token or "").split("_")
        expires = int(expires, 16)
    except ValueError:
        return False
    return expires >= time.time() and hmac.compare_digest(signature, _sign(user_id, digest, expires))
