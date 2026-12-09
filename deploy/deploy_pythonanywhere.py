#!/usr/bin/env python3
"""Deploy the THE ZULFIQAR TRADERS site to PythonAnywhere (free plan) using its REST API.

Usage:
    export PYTHONANYWHERE_USERNAME=<your PA username>
    export API_TOKEN=<your PA API token>
    python3 deploy/deploy_pythonanywhere.py

It uploads the project files, creates (or updates) the web app, points the
WSGI entry point at the project, maps /static/ directly to nginx-equivalent
speed, and reloads the site.  Safe to re-run: files are simply overwritten,
and store.db on the server is only uploaded if --force-db is given.
"""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

import requests

from pythonanywhere_core.files import Files
from pythonanywhere_core.webapp import Webapp
from pythonanywhere_core.exceptions import PythonAnywhereApiException

SRC = Path(__file__).resolve().parent.parent
USERNAME = os.environ.get("PYTHONANYWHERE_USERNAME")
TOKEN = os.environ.get("API_TOKEN")
DOMAIN = "thezulfiqartraders.com"
PROJECT_REMOTE = f"/home/{USERNAME}/zulfiqar-traders"
PYTHON_VERSION = "3.12"

SKIP_DIRS = {"__pycache__", "deploy", "backups", ".git"}
SKIP_NAMES = {".DS_Store", ".env", ".env.example", "store.db"}
SKIP_SUFFIXES = {".pyc"}
FORCE_DB = "--force-db" in sys.argv


def require_env() -> None:
    missing = [k for k in ("PYTHONANYWHERE_USERNAME", "API_TOKEN") if not os.environ.get(k)]
    if missing:
        sys.exit(f"Set these environment variables first: {', '.join(missing)}")


def upload_tree(files: Files) -> int:
    count = 0
    for path in sorted(SRC.rglob("*")):
        if path.is_dir():
            continue
        rel_parts = path.relative_to(SRC).parts
        if any(p in SKIP_DIRS for p in rel_parts):
            continue
        if path.name in SKIP_NAMES and not (path.name == "store.db" and FORCE_DB):
            continue
        if path.suffix in SKIP_SUFFIXES:
            continue
        remote = f"{PROJECT_REMOTE}/{'/'.join(rel_parts)}"
        status = upload_file(files, remote, path.read_bytes())
        count += 1
        print(f"  uploaded {'/'.join(rel_parts)} ({status})")
        time.sleep(0.4)
    return count


def upload_file(files: Files, remote: str, content: bytes, attempts: int = 8) -> int:
    """Upload one file, backing off politely when the API throttles us (429)."""
    delay = 5
    for attempt in range(attempts):
        try:
            return files.path_post(remote, content)
        except PythonAnywhereApiException as exc:
            msg = str(exc)
            if "[429]" not in msg or attempt == attempts - 1:
                raise
            wait = delay
            match = re.search(r"Expected available in (\d+) seconds", msg)
            if match:
                wait = int(match.group(1)) + 1
            print(f"    throttled — waiting {wait}s...")
            time.sleep(wait)
            delay = min(delay * 2, 120)
    raise RuntimeError("unreachable")


def ensure_webapp(webapps_url: str) -> None:
    existing = {w["domain_name"]: w for w in Webapp.list_webapps()}
    if DOMAIN in existing:
        print(f"Web app already exists for {DOMAIN} — updating it.")
        resp = requests.patch(
            f"{webapps_url}{DOMAIN}/",
            headers={"Authorization": f"Token {TOKEN}"},
            data={"source_directory": PROJECT_REMOTE},
            timeout=60,
        )
        resp.raise_for_status()
        return

    print(f"Creating web app {DOMAIN} ({PYTHON_VERSION})...")
    resp = requests.post(
        webapps_url,
        headers={"Authorization": f"Token {TOKEN}"},
        data={"domain_name": DOMAIN, "python_version": f"python{PYTHON_VERSION.replace('.', '')}"},
        timeout=120,
    )
    if not resp.ok:
        raise PythonAnywhereApiException(f"POST webapps failed: {resp.status_code} {resp.text}")
    print(f"  created: {resp.json()}")
    resp = requests.patch(
        f"{webapps_url}{DOMAIN}/",
        headers={"Authorization": f"Token {TOKEN}"},
        data={"source_directory": PROJECT_REMOTE},
        timeout=60,
    )
    resp.raise_for_status()


def wsgi_content() -> str:
    return f'''"""WSGI entry point for THE ZULFIQAR TRADERS on PythonAnywhere."""
import os
import sys

PROJECT_HOME = "{PROJECT_REMOTE}"
if PROJECT_HOME not in sys.path:
    sys.path.insert(0, PROJECT_HOME)

# Load environment variables from .env (the app itself does not read it).
_env_file = os.path.join(PROJECT_HOME, ".env")
if os.path.exists(_env_file):
    with open(_env_file, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line or _line.startswith("#") or "=" not in _line:
                continue
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())

from app import app as application  # noqa: E402
'''


def install_wsgi(files: Files, webapp: Webapp) -> str:
    info = webapp.get()
    wsgi_path = info.get("wsgi_file") or f"/var/www/{DOMAIN.replace('.', '_')}_wsgi.py"
    files.path_post(wsgi_path, wsgi_content().encode())
    print(f"  WSGI file: {wsgi_path}")
    return wsgi_path


def ensure_static_mapping(webapp: Webapp) -> None:
    resp = requests.post(
        f"{webapp.domain_url}static_files/",
        headers={"Authorization": f"Token {TOKEN}"},
        json={"url": "/static/", "path": f"{PROJECT_REMOTE}/static"},
        timeout=60,
    )
    if resp.status_code == 201:
        print("  static mapping added: /static/")
    elif resp.status_code in (200, 409):
        print("  static mapping already present")
    else:
        print(f"  static mapping skipped ({resp.status_code} {resp.text})")


def wait_for_site(timeout: int = 120) -> int:
    url = f"https://{DOMAIN}/"
    deadline = time.time() + timeout
    last_status = 0
    while time.time() < deadline:
        try:
            r = requests.get(url, timeout=30, allow_redirects=True)
            last_status = r.status_code
            print(f"  {url} -> {r.status_code}")
            if r.status_code == 200:
                return r.status_code
        except requests.RequestException as exc:
            print(f"  {url} -> {exc}")
        time.sleep(10)
    return last_status


def show_error_log(files: Files) -> None:
    try:
        raw = files.path_get(f"/var/log/{DOMAIN}.error.log")
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        print("---- last 30 lines of error log ----")
        print("\n".join(text.splitlines()[-30:]))
    except Exception as exc:  # noqa: BLE001
        print(f"(could not read error log: {exc})")


def main() -> None:
    require_env()
    print(f"Source: {SRC}")
    print(f"Target: {USERNAME}@PythonAnywhere -> https://{DOMAIN}/")
    files = Files()
    webapp = Webapp(DOMAIN)

    print("\n1) Uploading files...")
    n = upload_tree(files)
    print(f"   {n} files uploaded.")

    print("\n2) Creating/updating web app...")
    ensure_webapp(webapp.webapps_url)

    print("\n3) Installing WSGI entry point...")
    install_wsgi(files, webapp)

    print("\n4) Static file mapping...")
    ensure_static_mapping(webapp)

    print("\n5) Reloading...")
    webapp.reload()
    print("   reloaded.")

    print("\n6) Waiting for the site...")
    status = wait_for_site()
    if status != 200:
        print("\nSite not returning 200 yet — error log:")
        show_error_log(files)
        sys.exit(1)

    print(f"\nLIVE: https://{DOMAIN}/")


if __name__ == "__main__":
    main()
