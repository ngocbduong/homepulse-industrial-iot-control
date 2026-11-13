"""Create .env with a fresh random owner password. Run once: python tools/init_env.py

There are no default passwords in this project: every installation gets its own.
The file is listed in .gitignore and must never be committed.
"""
from __future__ import annotations

import secrets
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def main() -> None:
    if ENV_FILE.exists():
        print(f"{ENV_FILE} already exists; leaving it untouched. Delete it first to generate a new password.")
        return
    owner_password = secrets.token_urlsafe(12)
    ENV_FILE.write_text(f"HOMEPULSE_OWNER_PASSWORD={owner_password}\n", encoding="utf-8")
    print(f"Wrote {ENV_FILE}")
    print("Sign in with   username: owner")
    print(f"               password: {owner_password}")
    print("The password applies when the database is first created (docker compose down -v resets it).")


if __name__ == "__main__":
    main()
