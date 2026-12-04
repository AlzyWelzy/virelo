# SPDX-License-Identifier: AGPL-3.0-or-later
"""Administrative command line: `virelo-cli --help` (inside the api container)."""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import time
from pathlib import Path

import typer
from sqlalchemy import create_engine, func, select, text

from virelo.config import get_settings

app = typer.Typer(no_args_is_help=True, help="Virelo administration")
db_app = typer.Typer(no_args_is_help=True, help="Database")
admin_app = typer.Typer(no_args_is_help=True, help="Administrators")
models_app = typer.Typer(no_args_is_help=True, help="Models")
email_app = typer.Typer(no_args_is_help=True, help="Outgoing email")
app.add_typer(db_app, name="db")
app.add_typer(email_app, name="email")
app.add_typer(admin_app, name="admin")
app.add_typer(models_app, name="models")

BACKEND_DIR = Path(__file__).resolve().parents[2]


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Apply migrations and make sure the restricted application role is configured."""
    from alembic import command
    from alembic.config import Config

    s = get_settings()
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", s.database_owner_url)
    for attempt in range(30):
        try:
            command.upgrade(cfg, "head")
            break
        except Exception as e:  # database still starting
            if attempt == 29:
                raise
            typer.echo(f"waiting for database: {e.__class__.__name__}")
            time.sleep(2)
    pw = os.environ.get("VIRELO_DB_APP_PASSWORD", "")
    eng = create_engine(s.database_owner_url)
    with eng.begin() as c:
        if pw:
            from psycopg import sql

            raw = c.connection.driver_connection
            raw.execute(
                sql.SQL("ALTER ROLE virelo_app WITH LOGIN NOBYPASSRLS PASSWORD {}").format(sql.Literal(pw))
            )
        # Tables the app role has no privilege on at all get the usual four (a safety net for tables created
        # before the default privileges existed). Tables a migration restricted on purpose, such as
        # workspace_invitations (UPDATE of two columns only), already hold some privilege and are left alone: a
        # blanket GRANT ... ON ALL TABLES would silently undo those restrictions.
        c.execute(text(_GRANT_UNGRANTED))
        c.execute(text("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO virelo_app"))
        c.execute(text("REVOKE ALL ON TABLE alembic_version FROM virelo_app"))
    import asyncio

    from virelo.inference.registry import sync_catalog

    asyncio.run(sync_catalog())
    typer.echo("database is up to date; model catalog synced")


_GRANT_UNGRANTED = """
DO $$
DECLARE t record;
BEGIN
  FOR t IN
    SELECT c.oid, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') AND c.relname <> 'alembic_version'
      AND NOT has_table_privilege('virelo_app', c.oid, 'SELECT, INSERT, UPDATE, DELETE')
      AND NOT has_any_column_privilege('virelo_app', c.oid, 'SELECT, INSERT, UPDATE')
  LOOP
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON public.%I TO virelo_app', t.relname);
  END LOOP;
END $$;
"""


@email_app.command("set")
def email_set(
    provider: str = typer.Option(..., help="smtp | ses_smtp | resend | brevo"),
    from_address: str = typer.Option(...),
    from_name: str = "Virelo",
    host: str = "",
    port: int = 587,
    security: str = typer.Option("starttls", help="starttls | ssl | none"),
    username: str = "",
    secret_stdin: bool = typer.Option(
        False, "--secret-stdin", help="Read the SMTP password (or API key for resend/brevo) from stdin"
    ),
) -> None:
    """Configure outgoing email. Secrets are read from stdin, never from arguments, and stored encrypted."""
    import sys

    from virelo.services import email as email_service
    from virelo.services.settings_store import get_setting, put_setting

    if provider not in ("smtp", "ses_smtp", "resend", "brevo"):
        raise typer.BadParameter("unknown provider")
    if security not in ("starttls", "ssl", "none"):
        raise typer.BadParameter("unknown security mode")
    value = sys.stdin.readline().rstrip("\r\n") if secret_stdin else None

    async def run() -> None:
        from virelo.db import db_session

        async with db_session(is_admin=True) as s:
            _, secret = await get_setting(s, email_service.SETTING_KEY)
            if value is not None:
                secret["api_key" if provider in ("resend", "brevo") else "password"] = value
            cfg = dict(
                provider=provider,
                from_address=from_address,
                from_name=from_name,
                host=host,
                port=port,
                security=security,
                username=username,
            )
            await put_setting(s, email_service.SETTING_KEY, cfg, secret, actor=None)
        typer.echo(f"Email provider set to {provider} ({from_address}).")

    asyncio.run(run())


@email_app.command("test")
def email_test(to: str = typer.Option(..., help="Recipient")) -> None:
    """Send a test message synchronously with the stored settings."""
    from virelo.services import email as email_service
    from virelo.services.settings_store import get_setting

    async def run() -> None:
        from virelo.db import db_session

        async with db_session(is_admin=True) as s:
            cfg, secret = await get_setting(s, email_service.SETTING_KEY)
        used = await email_service.deliver(
            cfg, secret, to, "Virelo test email", "This is a test message from your Virelo installation.\n"
        )
        typer.echo(f"Sent via {used}.")

    asyncio.run(run())


@admin_app.command("ensure")
def admin_ensure(
    email: str = typer.Option(..., help="Administrator email"),
    name: str = "",
    show_link: bool = typer.Option(
        False, "--show-link", help="Print the set-password link even if it is emailed"
    ),
) -> None:
    """Create (or promote) an administrator and send a one-time link to set the password."""

    async def run() -> None:
        from virelo.api.routers.auth import issue_email_token, link, notify_after_commit, send_email
        from virelo.db import db_session
        from virelo.db.models import TokenPurpose, User, UserStatus
        from virelo.services import email as email_service
        from virelo.services.settings_store import get_setting

        outbox: list[str] = []
        async with db_session(is_admin=True) as s:
            u = await s.scalar(select(User).where(func.lower(User.email) == email.lower()))
            created = u is None
            if created:
                u = User(email=email.lower(), name=name, status=UserStatus.active, is_superadmin=True)
                s.add(u)
                await s.flush()
            else:
                u.is_superadmin = True
                if u.status != UserStatus.active:
                    u.status = UserStatus.active
            if created or not u.password_hash:
                token = await issue_email_token(s, u, TokenPurpose.setup_account)
                url = link("/reset-password", token)
                outbox.append(
                    await send_email(
                        s,
                        u.email,
                        "Set up your Virelo administrator account",
                        f"Your Virelo administrator account is ready.\n\nSet your password:\n\n{url}\n\n"
                        "Then enable two-factor authentication under Settings → Security (required for administrators).\n",
                    )
                )
                cfg, _ = await get_setting(s, email_service.SETTING_KEY)
                if cfg.get("provider") and not show_link:
                    typer.echo(
                        f"Administrator {u.email}: a link to set the password was emailed (valid 7 days)."
                    )
                else:
                    # No email configured yet: the operator has to pass the link on themselves.
                    typer.echo(f"Administrator {u.email}: set the password at\n  {url}\n(link valid 7 days)")
            else:
                typer.echo(f"Administrator {u.email} already has a password.")
        await notify_after_commit(outbox)

    asyncio.run(run())


@models_app.command("pull")
def models_pull(
    repo: str,
    include: list[str] = typer.Option([], help="glob of files to include"),
    exclude: list[str] = typer.Option([], help="glob of files to exclude"),
    revision: str = "main",
) -> None:
    """Download a model from Hugging Face into the models directory (parallel, resumable)."""
    from virelo.inference.downloader import _token_from_env, download

    s = get_settings()
    download(repo, s.models_dir, revision=revision, include=include, exclude=exclude, token=_token_from_env())


@models_app.command("list")
def models_list() -> None:
    """List downloaded models."""
    for meta in sorted(get_settings().models_dir.glob("*/*/.virelo-model.json")):
        d = json.loads(meta.read_text())
        typer.echo(f"{d['repo']:<55} {d['bytes'] / 1e9:6.1f} GB  {meta.parent}")


@models_app.command("bench")
def models_bench(requests: int = 8, concurrency: int = 4, max_tokens: int = 256) -> None:
    """Measure latency and throughput of the running language model."""
    import httpx

    s = get_settings()
    prompt = "Explain in about 150 words how a GPU scheduler can share two GPUs between chat and image jobs."

    async def one(c: httpx.AsyncClient) -> tuple[float, float, int]:
        start = time.perf_counter()
        first = None
        tokens = 0
        async with c.stream(
            "POST",
            f"{s.llm_base_url}/chat/completions",
            json={
                "model": s.llm_model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens,
                "stream": True,
                "stream_options": {"include_usage": True},
            },
        ) as r:
            async for line in r.aiter_lines():
                if not line.startswith("data: ") or line.endswith("[DONE]"):
                    continue
                d = json.loads(line[6:])
                if d.get("choices") and first is None:
                    first = time.perf_counter() - start
                if d.get("usage"):
                    tokens = d["usage"]["completion_tokens"]
        return first or 0.0, time.perf_counter() - start, tokens

    async def run() -> None:
        sem = asyncio.Semaphore(concurrency)
        async with httpx.AsyncClient(timeout=300) as c:

            async def guarded():
                async with sem:
                    return await one(c)

            t0 = time.perf_counter()
            res = await asyncio.gather(*[guarded() for _ in range(requests)])
            wall = time.perf_counter() - t0
        ttft = [r[0] for r in res]
        per_stream = [r[2] / (r[1] - r[0]) for r in res if r[1] > r[0] and r[2]]
        total = sum(r[2] for r in res)
        typer.echo(
            json.dumps(
                {
                    "model": s.llm_model,
                    "requests": requests,
                    "concurrency": concurrency,
                    "ttft_s_median": round(statistics.median(ttft), 3),
                    "decode_tok_s_per_stream_median": round(statistics.median(per_stream), 1)
                    if per_stream
                    else None,
                    "aggregate_tok_s": round(total / wall, 1),
                    "wall_s": round(wall, 1),
                },
                indent=2,
            )
        )

    asyncio.run(run())
