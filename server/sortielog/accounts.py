"""Accounts: a name, a salted password hash, and a key for the addon.

None of this guards anything secret; it's game data. It's here so each upload belongs to
someone (and can be left out later if it turns out to be bad), and so the site shows a player
their own characters.

    passwords   scrypt with a random 16-byte salt per account, stored as
                "scrypt$<n>$<r>$<p>$<salt hex>$<hash hex>". Never stored or logged in the clear.
    keys        what the addon sends ("srt-..."). Only its SHA-256 is stored, so a key is shown
                once, when it's made; a lost one is replaced, not recovered.
    sign-ins    a random token in an HttpOnly cookie; only its SHA-256 is stored.
    run links   a random slug per run, so a run can be shared by link but not found by guessing.
"""

import hashlib
import hmac
import re
import secrets

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1
NAME = re.compile(r"^[a-z0-9_]{3,20}$")
RESERVED = {"anonymous", "admin", "default", "none", "null"}
MIN_PASSWORD = 8
COOKIE = "slog_session"
SESSION_DAYS = 30


def clean_name(text):
    """An account name as stored (lower case), or None if it isn't allowed."""
    name = (text or "").strip().lower()
    return name if NAME.match(name) and name not in RESERVED else None


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def check_password(password, stored):
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        found = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(digest) // 2)
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(found.hex(), digest)


def digest(secret):
    """What's stored in place of a key or a sign-in token."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


# Keys get typed into the game by hand, so they use lower-case letters and digits only, without
# the ones that are mistaken for each other: no i, l or 1, and no o or 0. In groups of four.
KEY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
KEY_GROUPS = 6   # 24 characters from 31: about 119 random bits


def new_key():
    groups = ["".join(secrets.choice(KEY_ALPHABET) for _ in range(4)) for _ in range(KEY_GROUPS)]
    return "srt-" + "-".join(groups)   # the prefix follows the same rule: "slk_" had an l in it


def new_session():
    return secrets.token_urlsafe(32)


def new_slug():
    return secrets.token_urlsafe(9)   # 72 random bits: shareable, not guessable
