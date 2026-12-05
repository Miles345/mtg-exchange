"""Password hashing (stdlib scrypt) and a tiny login throttle."""
import hashlib
import hmac
import secrets
import time
from collections import defaultdict

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=_N, r=_R, p=_P, dklen=32)
    return hmac.compare_digest(digest.hex(), digest_hex)


MIN_PASSWORD_LENGTH = 8

# Failed logins per client address: (count, first failure time). Resets after the window.
_failures: dict[str, tuple[int, float]] = defaultdict(lambda: (0, 0.0))
MAX_FAILURES = 10
WINDOW_SECONDS = 15 * 60


def login_blocked(client: str) -> bool:
    count, since = _failures[client]
    if since and time.time() - since > WINDOW_SECONDS:
        _failures.pop(client, None)
        return False
    return count >= MAX_FAILURES


def record_failure(client: str) -> None:
    count, since = _failures[client]
    _failures[client] = (count + 1, since or time.time())


def clear_failures(client: str) -> None:
    _failures.pop(client, None)
