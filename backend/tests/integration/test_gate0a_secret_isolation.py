"""Gate 0/A probe: credential secret isolation under PostgreSQL RLS.

Narrow, security-focused companion to ``test_tenant_isolation_rls.py``. It is
run only by the manual ``security-verification`` workflow against disposable
databases/roles; it is intentionally not part of the default backend suite.

What this proves:

* the application LOGIN role (``agencyos_api``) is a non-superuser member of
  ``agencyos_app`` and does **not** bypass RLS;
* with no tenant context the member role sees zero credential rows, and with a
  tenant context it sees only that tenant's credential rows (including a
  primary-key lookup of the other tenant's row);
* ``CredentialService.get_secret`` returns the caller tenant's plaintext and
  raises ``credential.not_found`` for another tenant, without ever returning
  the other tenant's secret;
* the worker LOGIN role (``agencyos_workers``) is a member of the BYPASSRLS
  ``agencyos_worker`` group and, when the session resolves to that role
  (``SET ROLE`` or the ``role`` startup parameter, as documented), sees the
  cross-tenant rows while the app role cannot.

All database access goes through the existing project interfaces
(``CredentialService``, ``activate_org``, ``_restore_tenant_guc``).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

pytest.importorskip("psycopg2")
import psycopg2  # noqa: E402
from psycopg2 import sql  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy import text as sa_text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool  # noqa: E402

from _pg_helpers import dsn_for_database, ensure_compat_roles, run_migrations  # noqa: E402
from app.core.database import _restore_tenant_guc  # noqa: E402
from app.core.errors import AppError  # noqa: E402
from app.core.kms import get_kms_provider  # noqa: E402
from app.core.tenant_context import (  # noqa: E402
    activate_org,
    set_current_organization_id,
)
from app.services.credential_service import CredentialService  # noqa: E402

ADMIN_URL = os.getenv("TEST_POSTGRES_URL", "")
MEMBER_URL = os.getenv("DATABASE_URL", "")
WORKER_URL = os.getenv("WORKER_DATABASE_URL", "")

ORG_A = uuid.UUID("00000000-0000-0000-0000-0000000000c1")
ORG_B = uuid.UUID("00000000-0000-0000-0000-0000000000c2")
USER_A = uuid.UUID("00000000-0000-0000-0000-0000000000c3")
USER_B = uuid.UUID("00000000-0000-0000-0000-0000000000c4")
CRED_A = uuid.UUID("00000000-0000-0000-0000-0000000000c5")
CRED_B = uuid.UUID("00000000-0000-0000-0000-0000000000c6")

pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and MEMBER_URL and WORKER_URL),
    reason="isolated member-role PostgreSQL DSNs are not configured",
)


def _member_url_for(db_name: str, base_url: str) -> str:
    """Keep the member credentials but point the engine at the disposable DB."""
    return dsn_for_database(base_url, db_name)


def _async_engine(db_name: str, base_url: str):
    engine = create_async_engine(
        _member_url_for(db_name, base_url),
        poolclass=NullPool,
    )
    event.listen(engine.sync_engine, "begin", _restore_tenant_guc)
    return engine


def _seed_member_fixture(conn, *, secret_a: str, secret_b: str, db_name: str) -> None:
    provider = get_kms_provider()
    key_version = provider.current_key_version()
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO agencyos_api, agencyos_workers").format(
                sql.Identifier(db_name)
            )
        )
        cur.execute("GRANT USAGE ON SCHEMA public TO agencyos_api, agencyos_workers")
        cur.execute(
            """
            INSERT INTO public.organizations (id, name, slug) VALUES
              (%s, 'Probe Alpha', 'probe-alpha'),
              (%s, 'Probe Beta',  'probe-beta')
            """,
            (str(ORG_A), str(ORG_B)),
        )
        cur.execute(
            """
            INSERT INTO public.users (id, organization_id, email, full_name) VALUES
              (%s, %s, 'probe-a@example.com', 'Probe A'),
              (%s, %s, 'probe-b@example.com', 'Probe B')
            """,
            (str(USER_A), str(ORG_A), str(USER_B), str(ORG_B)),
        )
        cur.execute(
            """
            INSERT INTO public.credentials
              (id, organization_id, name, credential_type, encrypted_value,
               value_preview, created_by_user_id, key_version)
            VALUES
              (%s, %s, 'probe-a-key', 'api_key', %s, 'probe-a***', %s, %s),
              (%s, %s, 'probe-b-key', 'api_key', %s, 'probe-b***', %s, %s)
            """,
            (
                str(CRED_A),
                str(ORG_A),
                provider.encrypt_secret(secret_a),
                str(USER_A),
                key_version,
                str(CRED_B),
                str(ORG_B),
                provider.encrypt_secret(secret_b),
                str(USER_B),
                key_version,
            ),
        )


@pytest.fixture(scope="module")
def seeded_db() -> Iterator[dict[str, Any]]:
    """Disposable migrated database plus two tenants, with member-role grants."""
    if not (ADMIN_URL and MEMBER_URL and WORKER_URL):
        pytest.fail("isolated member-role PostgreSQL DSNs are not configured")

    admin = psycopg2.connect(ADMIN_URL)
    admin.autocommit = True
    ensure_compat_roles(ADMIN_URL)
    db_name = f"agencyos_probe_{uuid.uuid4().hex[:8]}"
    with admin.cursor() as cur:
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))

    secret_a = f"probe-secret-a-{uuid.uuid4().hex}"
    secret_b = f"probe-secret-b-{uuid.uuid4().hex}"
    conn = None
    try:
        conn = psycopg2.connect(dsn_for_database(ADMIN_URL, db_name))
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TABLE public.schema_migrations ("
                " version text PRIMARY KEY,"
                " applied_at timestamptz NOT NULL DEFAULT now())"
            )
        conn.commit()
        run_migrations(conn)
        _seed_member_fixture(conn, secret_a=secret_a, secret_b=secret_b, db_name=db_name)
        conn.commit()
        yield {
            "db_name": db_name,
            "secret_a": secret_a,
            "secret_b": secret_b,
        }
    finally:
        set_current_organization_id(None)
        if conn is not None:
            conn.close()
        with admin.cursor() as cur:
            cur.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(db_name))
            )
        admin.close()


async def test_member_login_role_is_non_bypassing_app_member(seeded_db) -> None:
    engine = _async_engine(seeded_db["db_name"], MEMBER_URL)
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    sa_text(
                        "SELECT current_user, r.rolsuper, r.rolbypassrls, "
                        "pg_has_role(current_user, 'agencyos_app', 'MEMBER') "
                        "FROM pg_catalog.pg_roles r WHERE r.rolname = current_user"
                    )
                )
            ).one()
        assert row[0] == "agencyos_api"
        assert row[1] is False, "application LOGIN role must not be a superuser"
        assert row[2] is False, "application LOGIN role must not bypass RLS"
        assert row[3] is True, "application LOGIN role must be a member of agencyos_app"
    finally:
        await engine.dispose()


async def test_member_role_sees_only_the_active_tenant_credentials(seeded_db) -> None:
    engine = _async_engine(seeded_db["db_name"], MEMBER_URL)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    set_current_organization_id(None)
    try:
        async with factory() as session:
            assert (
                await session.execute(sa_text("SELECT count(*) FROM public.credentials"))
            ).scalar_one() == 0, "member role leaked credentials without tenant context"

            await activate_org(session, ORG_B)
            visible = set(
                (await session.execute(sa_text("SELECT id::text FROM public.credentials")))
                .scalars()
                .all()
            )
            assert visible == {str(CRED_B)}

            other_tenant_row = (
                await session.execute(
                    sa_text("SELECT id FROM public.credentials WHERE id = :credential_id"),
                    {"credential_id": CRED_A},
                )
            ).first()
            assert other_tenant_row is None, "RLS must hide the other tenant's credential row"

            await activate_org(session, ORG_A)
            visible = set(
                (await session.execute(sa_text("SELECT id::text FROM public.credentials")))
                .scalars()
                .all()
            )
            assert visible == {str(CRED_A)}
    finally:
        set_current_organization_id(None)
        await engine.dispose()


async def test_service_secret_access_is_tenant_scoped(seeded_db) -> None:
    engine = _async_engine(seeded_db["db_name"], MEMBER_URL)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    set_current_organization_id(None)
    try:
        async with factory() as session:
            await activate_org(session, ORG_A)
            service = CredentialService(session)

            assert await service.get_secret(ORG_A, CRED_A) == seeded_db["secret_a"]

            with pytest.raises(AppError) as other_tenant:
                await service.get_secret(ORG_B, CRED_A)
            assert other_tenant.value.code == "credential.not_found"

            with pytest.raises(AppError) as wrong_tenant:
                await service.get_secret(ORG_A, CRED_B)
            assert wrong_tenant.value.code == "credential.not_found"
    finally:
        set_current_organization_id(None)
        await engine.dispose()


async def test_worker_login_role_resolves_to_the_bypassing_group(seeded_db) -> None:
    engine = _async_engine(seeded_db["db_name"], WORKER_URL)
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    sa_text(
                        "SELECT current_user, r.rolsuper, r.rolbypassrls, "
                        "pg_has_role(current_user, 'agencyos_worker', 'MEMBER') "
                        "FROM pg_catalog.pg_roles r WHERE r.rolname = current_user"
                    )
                )
            ).one()
            assert row[0] == "agencyos_workers"
            assert row[1] is False, "worker LOGIN role must not be a superuser"
            assert row[2] is False, "BYPASSRLS belongs to the group, not the LOGIN role"
            assert row[3] is True, "worker LOGIN role must be a member of agencyos_worker"

            # Production resolves the worker session to agencyos_worker (SET ROLE
            # or the role startup parameter); only then does BYPASSRLS apply.
            await conn.execute(sa_text("SET ROLE agencyos_worker"))
            current = (await conn.execute(sa_text("SELECT current_user"))).scalar_one()
            count = (
                await conn.execute(sa_text("SELECT count(*) FROM public.credentials"))
            ).scalar_one()
        assert current == "agencyos_worker"
        assert count == 2, "worker group is expected to see both tenants (BYPASSRLS)"
    finally:
        await engine.dispose()
