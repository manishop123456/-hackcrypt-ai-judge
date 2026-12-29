"""Read and check the hosted settings. Error messages never contain a secret."""

import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

CERT = Path(__file__).with_name("supabase-ca.crt")
LOCAL = ("127.0.0.1", "localhost", "::1")


class ConfigError(RuntimeError):
    pass


def project_ref():
    host = urlsplit(os.getenv("SUPABASE_URL", "")).hostname or ""
    return host.split(".")[0] if host.endswith(".supabase.co") else "<project-ref>"


def expected(port):
    return (
        f"postgresql://postgres.{project_ref()}:<password>@"
        f"aws-<n>-<region>.pooler.supabase.com:{port}/postgres"
    )


def database(name, port):
    """Connection arguments for psycopg, from DATABASE_URL or MIGRATION_DATABASE_URL."""
    raw = os.getenv(name, "").strip()
    form = f" Copy it from Supabase > Connect. Expected form: {expected(port)}"
    if not raw:
        raise ConfigError(f"{name} is not set." + form)
    try:
        url = urlsplit(raw)
        found = url.port or 5432
    except ValueError:
        raise ConfigError(
            f"{name} cannot be read. Percent-encode special characters in the password."
            + form
        ) from None
    if url.scheme not in ("postgres", "postgresql"):
        raise ConfigError(f"{name} is not a PostgreSQL address." + form)
    if not url.hostname or not url.username or not url.password:
        raise ConfigError(f"{name} lacks a host, user or password." + form)
    host = url.hostname
    if re.fullmatch(r"db\.[a-z0-9]+\.supabase\.co", host):
        raise ConfigError(
            f"{name} is the direct address, which needs IPv6. Use the pooler address."
            + form
        )
    if host not in LOCAL and found != port:
        raise ConfigError(f"{name} uses port {found}, expected {port}." + form)
    args = dict(
        host=host,
        port=found,
        user=unquote(url.username),
        password=unquote(url.password),
        dbname=url.path.lstrip("/") or "postgres",
        connect_timeout=15,
    )
    if host in LOCAL:
        args["sslmode"] = "prefer"
    else:
        # Encrypted, and only to a server holding the Supabase certificate.
        args.update(sslmode="verify-full", sslrootcert=str(CERT))
    return args


def web_database():
    return database("DATABASE_URL", 6543)


def session_database():
    return database("MIGRATION_DATABASE_URL", 5432)


def storage():
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_SECRET_KEY", "").strip()
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.path) and parts.hostname not in LOCAL:
        raise ConfigError("SUPABASE_URL must look like https://<project-ref>.supabase.co")
    if not key.startswith(("sb_secret_", "eyJ")):
        raise ConfigError("SUPABASE_SECRET_KEY must be the secret key, not the publishable key.")
    return url, key


def origin():
    """The storage address the browser may load signed files from."""
    parts = urlsplit(os.getenv("SUPABASE_URL", ""))
    return f"{parts.scheme}://{parts.netloc}" if parts.netloc else ""
