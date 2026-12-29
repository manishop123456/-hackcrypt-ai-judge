"""Write the production settings for Vercel to a private file: python -m cloud.vercel_env

The file goes to data/, which Git and Vercel ignore. Values are never printed.
Passwords are stored as hashes. Gemini and Google keys stay on this computer.
"""

import json
import os
import secrets
import sys
from pathlib import Path

from cloud import config
from cloud.check import ROOT, load_settings


def settings():
    from passwords import password_hash

    config.web_database()
    config.storage()
    accounts = json.loads(os.environ["ACCOUNTS_JSON"])
    if set(accounts) != {"admin", "e2", "e3", "e4"}:
        raise config.ConfigError("ACCOUNTS_JSON must hold the four accounts.")
    if len(os.getenv("SESSION_SECRET", "")) < 32:
        raise config.ConfigError("SESSION_SECRET is too short.")
    values = {
        "JUDGE_BACKEND": "postgres",
        "ENVIRONMENT": "production",
        "DATABASE_URL": os.environ["DATABASE_URL"],
        "SUPABASE_URL": os.environ["SUPABASE_URL"],
        "SUPABASE_SECRET_KEY": os.environ["SUPABASE_SECRET_KEY"],
        # Must equal the local value. Duplicate detection and imported records depend on it.
        "SESSION_SECRET": os.environ["SESSION_SECRET"],
        "ACCOUNTS_JSON": json.dumps(
            {u: p if p.startswith("pbkdf2$") else password_hash(p) for u, p in accounts.items()},
            separators=(",", ":"),
        ),
        "CRON_SECRET": secrets.token_urlsafe(48),
        "GEMINI_DAILY_LIMIT": os.getenv("GEMINI_DAILY_LIMIT", "20"),
        "GEMINI_RPM": os.getenv("GEMINI_RPM", "2"),
        "ALLOW_GEMINI": "0",
    }
    if "--with-sheet" in sys.argv:
        # Without these the hosted site cannot read any participant record.
        if not os.getenv("GOOGLE_SHEET_ID"):
            raise config.ConfigError("GOOGLE_SHEET_ID is not set.")
        values.update(
            GOOGLE_SHEET_ID=os.environ["GOOGLE_SHEET_ID"],
            GOOGLE_SHEET_GID=os.getenv("GOOGLE_SHEET_GID", ""),
            GOOGLE_SHEET_RANGE=os.getenv("GOOGLE_SHEET_RANGE", "") or "Form Responses 1!A:Z",
        )
    return values


def main():
    load_settings()
    path = ROOT / "data" / "vercel-production.env"
    if path.exists():
        sys.exit("data/vercel-production.env already exists. Delete it to create a new one.")
    values = settings()
    Path(path).write_text("".join(f"{k}='{v}'\n" for k, v in values.items() if v), encoding="utf8")
    print("Wrote data/vercel-production.env with", ", ".join(k for k, v in values.items() if v))
    print("Import it in Vercel for Production only, then delete the file.")


if __name__ == "__main__":
    try:
        main()
    except (config.ConfigError, KeyError) as error:
        sys.exit(str(error))
