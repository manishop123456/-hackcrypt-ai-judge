import hashlib
import hmac
import secrets


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(salt), 600000
    )
    return "pbkdf2$" + salt + "$" + digest.hex()


def verify(password, encoded):
    return hmac.compare_digest(password_hash(password, encoded.split("$")[1]), encoded)
