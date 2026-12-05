"""Reversible encryption for API credential secrets.

HMAC signature verification (see `integrations.authentication`) requires the
server to recompute the same HMAC the client produced, which means the raw
secret must be recoverable. A one-way password hash (e.g. Django's
`make_password`) cannot support this — it is intentionally irreversible.

Instead we store the secret using symmetric encryption (Fernet/AES), keyed
from the project's `SECRET_KEY`. This is the same approach used by
Stripe/GitHub/AWS for webhook signing secrets, and keeps the plaintext
secret out of the database at rest without breaking HMAC verification.
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet():
    # Derive a stable 32-byte urlsafe-base64 key from Django's SECRET_KEY so
    # no separate key needs to be generated/stored/rotated. Rotating
    # DJANGO_SECRET_KEY invalidates existing encrypted secrets, exactly as
    # it already invalidates sessions and signed tokens elsewhere in Django.
    digest = hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(raw_secret: str) -> str:
    return _fernet().encrypt(raw_secret.encode("utf-8")).decode("utf-8")


def decrypt_secret(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Stored API credential secret could not be decrypted.") from exc
