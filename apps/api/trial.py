"""Trial mode — a locked-down, single-user hosted trial (not a fork).

Same crawler, planner, draft/certify flow and UI as the product. What trial
mode removes is *reach*, because a hosted API that accepts arbitrary DSNs or
server file paths is an SSRF / local-file-read service with a nice logo:

- `POST /v1/connections` accepts exactly one credential-free string,
  `verity-trial://pagila`. The server maps it to `VERITY_TRIAL_DATABASE_URL`
  (server env only). Any other DSN, host, sqlite path or connection type is
  403. Schemas are locked to `public`, sample values are locked off.
- The secret DSN is never written to a workspace: `connection.json` stores
  the alias and the alias is resolved from env at use time. So workspace
  state can be persisted to object storage without persisting a credential,
  and rotating the database password is an env change, not a data migration.
- The built-in demo is off entirely (mutations AND reads — see main.py).
- Workspace count, request body size and question length are capped.

Env is read on every call, not cached at import, so tests (and a redeploy
with a rotated DSN) never see a stale copy.

Auth is deliberately NOT here. On Vercel the gate is deployment protection
(Vercel Authentication, All Deployments — free on Hobby since 2026-09) with
the Python service private behind the Next.js proxy, plus `VERITY_API_KEY`
injected server-side by that proxy. An API key shipped in a client bundle
would be theatre, and a home-rolled passcode would be a second, weaker
identity system to get wrong. See docs/hosted-trial.md.
"""
import os
from urllib.parse import unquote, urlparse

ALIAS = "verity-trial://pagila"
MAX_WORKSPACES = 3
MAX_BODY_BYTES = 64 * 1024
TRIAL_SCHEMAS = ["public"]


class TrialForbidden(Exception):
    """403: the request asked for reach trial mode does not have."""


class TrialNotConfigured(Exception):
    """503: trial mode is on but the server-side database is not set up."""


def enabled():
    return os.environ.get("VERITY_TRIAL", "").strip().lower() in ("1", "true", "yes")


def database_url():
    return os.environ.get("VERITY_TRIAL_DATABASE_URL") or None


def is_alias_spec(conn_spec):
    return bool(conn_spec) and conn_spec.get("type") == "postgres" and conn_spec.get("dsn") == ALIAS


def scrub(text):
    """Remove the trial DSN (and its password) from anything user-facing.
    Driver errors like to echo connection parameters; the trial user pasted
    an alias and must never learn what it resolved to."""
    out = str(text)
    dsn = database_url()
    if dsn:
        out = out.replace(dsn, ALIAS)
        parsed = urlparse(dsn)
        password = parsed.password
        for secret in {password, unquote(password) if password else None}:
            if secret:
                out = out.replace(secret, "***")
        # driver errors also name the host and role ("connection to server at
        # ... for user ...") — the alias is all the trial user gets to know
        for ident in {parsed.hostname, parsed.username}:
            if ident and len(ident) > 2:
                out = out.replace(ident, "trial-database")
    return out


def plan_connection(body, existing_workspaces):
    """Validate a trial connection request. Returns (real_spec, stored_spec,
    notes) — real_spec carries the env DSN and exists only in memory for the
    crawl; stored_spec is what connection.json gets (the alias)."""
    if body.type != "postgres":
        raise TrialForbidden(
            f"trial mode: connection type {body.type!r} is not available; "
            f"the trial database is the only connectable warehouse")
    if body.path:
        raise TrialForbidden("trial mode: server file paths are not connectable")
    if (body.dsn or "").strip() != ALIAS:
        raise TrialForbidden(
            "trial mode: arbitrary database connections are disabled. "
            "Paste the trial connection string you were given, exactly.")
    if len(body.name or "") > 80:
        raise TrialForbidden("trial mode: workspace name too long (max 80 chars)")
    dsn = database_url()
    if not dsn:
        raise TrialNotConfigured(
            "trial mode is on but VERITY_TRIAL_DATABASE_URL is not set on the server")
    mine = [w for w in existing_workspaces if is_alias_spec(w.get("connection"))]
    if len(mine) >= MAX_WORKSPACES:
        raise TrialForbidden(
            f"trial mode: workspace limit reached ({MAX_WORKSPACES}). "
            "Teardown/redeploy to start over — workspaces are not deletable in the trial.")
    notes = []
    if body.include_samples or (body.schemas and body.schemas != TRIAL_SCHEMAS):
        notes.append("trial mode: schemas locked to 'public' and sample values locked "
                     "off, whatever the form asked for")
    return ({"type": "postgres", "dsn": dsn},
            {"type": "postgres", "dsn": ALIAS}, notes)


def resolve(conn_spec):
    """A stored connection spec -> a usable one. In trial mode anything that
    is not the alias is refused even if it is already on disk (a workspace
    created before trial mode, or state restored from somewhere else, must
    not become a way back to arbitrary reach)."""
    if not enabled():
        return conn_spec
    if not is_alias_spec(conn_spec):
        raise TrialForbidden("trial mode: this workspace is not the trial database")
    dsn = database_url()
    if not dsn:
        raise TrialNotConfigured(
            "trial mode is on but VERITY_TRIAL_DATABASE_URL is not set on the server")
    return {"type": "postgres", "dsn": dsn}
