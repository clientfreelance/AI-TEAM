import hashlib
import hmac
import json
import os
import time

import jwt
from cryptography.fernet import Fernet

from .config import get_settings


def _secret() -> str:
    key = get_settings().secret_key
    if len(key) < 32:
        raise RuntimeError("SECRET_KEY must be set to at least 32 characters")
    return key


def encrypt(data: dict) -> str:
    key = get_settings().encryption_key
    if not key:
        raise RuntimeError("ENCRYPTION_KEY is not set; refusing to store credentials")
    return Fernet(key.encode()).encrypt(json.dumps(data).encode()).decode()


def decrypt(token: str) -> dict:
    return json.loads(Fernet(get_settings().encryption_key.encode()).decrypt(token.encode()))


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt, digest = stored.split("$")
    check = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(check.hex(), digest)


def sign(claims: dict, ttl: int, purpose: str) -> str:
    return jwt.encode({**claims, "aud": purpose, "exp": int(time.time()) + ttl}, _secret(), "HS256")


def unsign(token: str, purpose: str) -> dict:
    return jwt.decode(token, _secret(), algorithms=["HS256"], audience=purpose)
