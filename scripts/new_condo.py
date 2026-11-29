"""Set up a new condo: its own database, its own portal, its web address, linked to belcentra.com.

Run by .github/workflows/new-condo.yml when the Belcentra admin presses "Create the condo". Each step is reported to
belcentra.com (/api/provision/<slug>/step), which shows the progress on the admin page. Safe to run again: every step
checks what already exists.

Needs (GitHub secrets): VERCEL_TOKEN, CONDOS_DB_ADMIN_URL (the shared condos database server), PROVISION_KEY (shared
with belcentra.com). Never prints a secret.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BELCENTRA = os.environ.get("BELCENTRA_URL", "https://belcentra.com").rstrip("/")
TEAM = os.environ.get("VERCEL_ORG_ID", "")
PROJECT_PREFIX = "belcentra-condo-"


class StepFailed(Exception):
    pass


def mask(value):
    if value:
        print(f"::add-mask::{value}", flush=True)


# --- belcentra.com --------------------------------------------------------------------------------------------------

def belcentra(method, path, payload=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    ts = str(int(time.time()))
    sig = hmac.new(os.environ["PROVISION_KEY"].encode(), f"provision.{ts}.".encode() + body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(BELCENTRA + path, data=body if method != "GET" else None, method=method, headers={
        "Content-Type": "application/json", "X-Belcentra-Time": ts, "X-Belcentra-Signature": sig,
        "User-Agent": "belcentra-setup"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read() or b"{}")


def report(slug, step, ok=True, note=""):
    belcentra("POST", f"/api/provision/{slug}/step", {"step": step, "ok": ok, "note": note})
    print(f"Step {step}: {'done' if ok else 'stopped: ' + note}", flush=True)


# --- Vercel -----------------------------------------------------------------------------------------------------------

def vercel(method, path, body=None, ok=(200, 201)):
    sep = "&" if "?" in path else "?"
    req = urllib.request.Request(f"https://api.vercel.com{path}{sep}teamId={TEAM}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {os.environ['VERCEL_TOKEN']}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        data = json.loads(exc.read() or b"{}")
        if exc.code in ok:
            return exc.code, data
        return exc.code, data


# --- the six steps --------------------------------------------------------------------------------------------------

def step_database(slug):
    """Its own login and its own schema on the shared condos server; no other condo's login can read it."""
    import psycopg
    from psycopg import sql
    admin_url = os.environ["CONDOS_DB_ADMIN_URL"]
    role = "c_" + slug.replace("-", "_")
    password = secrets.token_urlsafe(24)
    mask(password)
    with psycopg.connect(admin_url, autocommit=True, prepare_threshold=None) as conn:
        dbname = conn.info.dbname
        exists = conn.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone()
        verb = "ALTER" if exists else "CREATE"
        conn.execute(sql.SQL(verb + " ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(sql.Identifier(role), sql.Identifier(role)))
        conn.execute(sql.SQL("ALTER ROLE {} SET search_path = {}").format(sql.Identifier(role), sql.Identifier(role)))
        conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(dbname), sql.Identifier(role)))
    parts = urllib.parse.urlsplit(admin_url)
    admin_user = urllib.parse.unquote(parts.username or "")
    user = f"{role}.{admin_user.split('.', 1)[1]}" if "." in admin_user else role  # Supabase pooler: <role>.<project>
    host = parts.hostname
    app_url = (f"postgresql://{urllib.parse.quote(user)}:{urllib.parse.quote(password)}@{host}:6543/{dbname}"
               f"?sslmode={os.environ.get('CONDOS_DB_SSLMODE', 'require')}")  # always require in production
    mask(app_url)
    with psycopg.connect(app_url.replace(":6543/", f":{parts.port or 5432}/"), prepare_threshold=None) as conn:
        schema = conn.execute("select current_schema()").fetchone()[0]
        if schema != role:
            raise StepFailed("the new login doesn't land in its own schema")
    return app_url


def step_portal(slug, d, app_url):
    name = PROJECT_PREFIX + slug
    status, project = vercel("GET", f"/v9/projects/{name}", ok=(200, 404))
    if status == 404:
        status, project = vercel("POST", "/v11/projects", {"name": name, "framework": "flask"})
        if status not in (200, 201):
            raise StepFailed(f"Vercel refused the project ({status})")
    admin_password, cron, session_key = (secrets.token_urlsafe(24) for _ in range(3))
    for value in (admin_password, cron, session_key):
        mask(value)
    env = [("APP_DATABASE_URL", app_url, "sensitive"), ("SECRET_KEY", session_key, "sensitive"),
           ("CRON_SECRET", cron, "sensitive"), ("BELCENTRA_KEY", d["key"], "sensitive"),
           ("CONDO_NAME", d["name"], "plain"), ("CONDO_SLUG", slug, "plain"), ("CENTRAL_LOGIN", "1", "plain"),
           ("ACCOUNTS_URL", d["accounts_url"], "plain"), ("DEFAULT_LANGUAGE", d["language"], "plain"),
           ("ADMIN_EMAIL", d["board_email"], "plain"), ("ADMIN_NAME", d["board_name"], "plain"),
           ("ADMIN_PASSWORD", admin_password, "sensitive")]  # the portal's own first account; sign-in is at belcentra.com
    status, _ = vercel("POST", f"/v10/projects/{project['id']}/env?upsert=true",
                       [{"key": k, "value": v, "type": t, "target": ["production"]} for k, v, t in env])
    if status not in (200, 201):
        raise StepFailed(f"Vercel refused the settings ({status})")
    return project["id"], cron


def step_address(project_id, domain):
    status, data = vercel("POST", f"/v10/projects/{project_id}/domains", {"name": domain}, ok=(200, 201, 409))
    if status not in (200, 201, 409):
        raise StepFailed(f"Vercel refused {domain} ({status}: {data.get('error', {}).get('code', '')})")


def step_publish(project_id):
    env = dict(os.environ, VERCEL_PROJECT_ID=project_id, VERCEL_ORG_ID=TEAM)
    result = subprocess.run(["vercel", "deploy", "--prod", "--yes", f"--token={os.environ['VERCEL_TOKEN']}"],
                            env=env, capture_output=True, text=True)
    if result.returncode != 0:
        print(result.stderr[-2000:].replace(os.environ["VERCEL_TOKEN"], "***"))
        raise StepFailed("the first publication failed")


def step_link(domain, minutes=20):
    """Wait for https://<domain> to answer and send people to belcentra.com to sign in."""
    deadline = time.time() + minutes * 60
    last = ""
    while time.time() < deadline:
        try:
            req = urllib.request.Request(f"https://{domain}/login", headers={"User-Agent": "belcentra-setup"})
            opener = urllib.request.build_opener(NoRedirect)
            opener.open(req, timeout=15)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302) and "/sign-in" in (exc.headers.get("Location") or ""):
                return
            last = f"HTTP {exc.code}"
        except Exception as exc:  # DNS or certificate not ready yet
            last = type(exc).__name__
        time.sleep(20)
    raise StepFailed(f"{domain} doesn't answer yet ({last}): check the *.belcentra.com DNS record")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def step_board(domain, cron):
    """The portal creates the board member's account on its first start; send its member list to belcentra.com now."""
    req = urllib.request.Request(f"https://{domain}/sheet/cron", headers={"Authorization": f"Bearer {cron}",
                                                                         "User-Agent": "belcentra-setup"})
    try:
        urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as exc:
        raise StepFailed(f"the portal's first update failed (HTTP {exc.code})")


def main():
    slug = os.environ.get("SLUG", "").strip()
    if not re.match(r"^[a-z0-9](?:[a-z0-9-]{0,28}[a-z0-9])?$", slug):
        sys.exit("Not a valid condo address")
    d = belcentra("GET", f"/api/provision/{slug}")
    mask(d["key"])
    domain = d["domain"]
    current = 1
    try:
        app_url = step_database(slug)
        report(slug, 1)
        current = 2
        project_id, cron = step_portal(slug, d, app_url)
        report(slug, 2)
        current = 3
        step_address(project_id, domain)
        report(slug, 3)
        current = 4
        step_publish(project_id)
        report(slug, 4)
        current = 5
        step_link(domain)
        report(slug, 5)
        current = 6
        step_board(domain, cron)
        report(slug, 6)
    except StepFailed as exc:
        report(slug, current, ok=False, note=str(exc))
        sys.exit(1)
    except Exception as exc:  # never print secrets: just the kind of error
        report(slug, current, ok=False, note=f"unexpected error ({type(exc).__name__})")
        raise


if __name__ == "__main__":
    main()
