#!/usr/bin/env python3
"""Provision disposable member roles for the Gate 0/A security job.

Runs only against the job-local PostgreSQL service. Passwords and the
credential-encryption key are generated inside the job and written only to
``GITHUB_ENV`` for later steps; they are never printed or written to disk.

The provisioned identities are exactly the documented runtime pair:

* ``agencyos_api``     LOGIN, non-superuser, NOBYPASSRLS, member of ``agencyos_app``
* ``agencyos_workers`` LOGIN, non-superuser, NOBYPASSRLS, member of ``agencyos_worker``

Only ``agencyos_worker`` (NOLOGIN) carries BYPASSRLS.
"""

from __future__ import annotations

import os
import secrets
import sys
from urllib.parse import quote

import psycopg2
from psycopg2 import sql

APP_GROUP = "agencyos_app"
WORKER_GROUP = "agencyos_worker"
APP_LOGIN = "agencyos_api"
WORKER_LOGIN = "agencyos_workers"


def _required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"{name} is required")
    return value


def _write_github_env(entries: dict[str, str]) -> None:
    path = os.environ.get("GITHUB_ENV", "")
    if not path:
        raise SystemExit(
            "GITHUB_ENV is required; refusing to write generated credentials elsewhere"
        )
    for key, value in entries.items():
        if "\n" in value or "\r" in value:
            raise SystemExit(f"refusing to write a multi-line value for {key}")
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        for key, value in entries.items():
            handle.write(f"{key}={value}\n")


def _ensure_role(cur, name: str, create_sql: str) -> None:
    # ``name`` and ``create_sql`` are module constants, never user input.
    cur.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = '{name}'
            ) THEN
                {create_sql};
            END IF;
        END
        $$;
        """
    )


def _role_attributes(cur, role: str) -> tuple[bool, bool, bool]:
    cur.execute(
        "SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = %s",
        (role,),
    )
    row = cur.fetchone()
    if row is None:
        raise SystemExit(f"role {role} was not created")
    return bool(row[0]), bool(row[1]), bool(row[2])


def _is_member(cur, member: str, group: str) -> bool:
    cur.execute("SELECT pg_has_role(%s, %s, 'MEMBER')", (member, group))
    row = cur.fetchone()
    return bool(row and row[0])


def main() -> int:
    admin_password = _required("ADMIN_PASSWORD")
    host = _required("POSTGRES_HOST")
    port = _required("POSTGRES_PORT")
    admin_user = _required("POSTGRES_USER")
    admin_db = _required("POSTGRES_DB")
    app_db = os.environ.get("APP_DB", "agencyos")

    api_password = secrets.token_hex(24)
    workers_password = secrets.token_hex(24)
    credentials_key = secrets.token_hex(32)

    dsn = (
        f"postgresql://{quote(admin_user, safe='')}:{quote(admin_password, safe='')}"
        f"@{host}:{port}/{quote(admin_db, safe='')}"
    )

    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            _ensure_role(cur, APP_GROUP, "CREATE ROLE agencyos_app NOLOGIN NOSUPERUSER NOBYPASSRLS")
            _ensure_role(
                cur,
                WORKER_GROUP,
                "CREATE ROLE agencyos_worker NOLOGIN NOSUPERUSER BYPASSRLS",
            )
            _ensure_role(cur, APP_LOGIN, "CREATE ROLE agencyos_api LOGIN")
            _ensure_role(cur, WORKER_LOGIN, "CREATE ROLE agencyos_workers LOGIN")

            cur.execute(
                sql.SQL(
                    "ALTER ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS "
                    "NOCREATEDB NOCREATEROLE NOREPLICATION"
                ).format(sql.Identifier(APP_GROUP))
            )
            cur.execute(
                sql.SQL(
                    "ALTER ROLE {} NOLOGIN NOSUPERUSER BYPASSRLS "
                    "NOCREATEDB NOCREATEROLE NOREPLICATION"
                ).format(sql.Identifier(WORKER_GROUP))
            )
            for login in (APP_LOGIN, WORKER_LOGIN):
                cur.execute(
                    sql.SQL(
                        "ALTER ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS "
                        "NOCREATEDB NOCREATEROLE NOREPLICATION"
                    ).format(sql.Identifier(login))
                )
            cur.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(APP_LOGIN), sql.Literal(api_password)
                )
            )
            cur.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(WORKER_LOGIN), sql.Literal(workers_password)
                )
            )
            cur.execute(
                sql.SQL("GRANT {} TO {}").format(
                    sql.Identifier(APP_GROUP), sql.Identifier(APP_LOGIN)
                )
            )
            cur.execute(
                sql.SQL("GRANT {} TO {}").format(
                    sql.Identifier(WORKER_GROUP), sql.Identifier(WORKER_LOGIN)
                )
            )

            expected = {
                APP_GROUP: (False, False, False),
                WORKER_GROUP: (False, False, True),
                APP_LOGIN: (True, False, False),
                WORKER_LOGIN: (True, False, False),
            }
            for role, desired in expected.items():
                actual = _role_attributes(cur, role)
                if actual != desired:
                    raise SystemExit(
                        f"role {role} attributes are {actual}, expected {desired}"
                    )
            if not _is_member(cur, APP_LOGIN, APP_GROUP):
                raise SystemExit(f"{APP_LOGIN} is not a member of {APP_GROUP}")
            if not _is_member(cur, WORKER_LOGIN, WORKER_GROUP):
                raise SystemExit(f"{WORKER_LOGIN} is not a member of {WORKER_GROUP}")
            # The LOGIN roles must not inherit BYPASSRLS; only the worker group
            # carries it, and the worker session must resolve to that group.
            if _role_attributes(cur, APP_LOGIN)[2] or _role_attributes(cur, WORKER_LOGIN)[2]:
                raise SystemExit("a LOGIN role unexpectedly carries BYPASSRLS")
    finally:
        conn.close()

    # Register masking BEFORE the generated credentials are exported through
    # GITHUB_ENV, so no later step can echo them into the job log.
    print(f"::add-mask::{admin_password}")
    print(f"::add-mask::{api_password}")
    print(f"::add-mask::{workers_password}")
    print(f"::add-mask::{credentials_key}")

    _write_github_env(
        {
            "TEST_POSTGRES_URL": (
                f"postgresql://{quote(admin_user, safe='')}:{quote(admin_password, safe='')}"
                f"@{host}:{port}/{quote(admin_db, safe='')}"
            ),
            "DATABASE_URL": (
                f"postgresql+asyncpg://{APP_LOGIN}:{api_password}@{host}:{port}/{app_db}"
            ),
            "WORKER_DATABASE_URL": (
                f"postgresql+asyncpg://{WORKER_LOGIN}:{workers_password}@{host}:{port}/{app_db}"
            ),
            "CREDENTIALS_ENC_KEY": credentials_key,
            "CREDENTIAL_KEY_VERSION": "1",
        }
    )
    print(
        "Provisioned job-local roles: "
        f"{APP_LOGIN} -> {APP_GROUP}; {WORKER_LOGIN} -> {WORKER_GROUP}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
