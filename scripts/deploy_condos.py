"""Publish the latest code to every condo added from the admin page (Vercel projects named belcentra-condo-<slug>).
Run by .github/workflows/deploy.yml after the tests pass. Condo 5077 and the demo are deployed by their own jobs."""
import json
import os
import subprocess
import sys
import urllib.request

TEAM = os.environ["VERCEL_ORG_ID"]
PREFIX = "belcentra-condo-"


def projects():
    out, until = [], None
    while True:
        url = f"https://api.vercel.com/v9/projects?teamId={TEAM}&search={PREFIX}&limit=100" + (f"&until={until}" if until else "")
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {os.environ['VERCEL_TOKEN']}"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
        out += [p for p in data.get("projects", []) if p["name"].startswith(PREFIX)]
        until = (data.get("pagination") or {}).get("next")
        if not until:
            return out


failed = []
for p in projects():
    print(f"Publishing {p['name']}", flush=True)
    env = dict(os.environ, VERCEL_PROJECT_ID=p["id"])
    if subprocess.run(["vercel", "deploy", "--prod", "--yes", f"--token={os.environ['VERCEL_TOKEN']}"], env=env).returncode:
        failed.append(p["name"])
if failed:
    sys.exit("Not published: " + ", ".join(failed))
