"""The local website: serves static/ and a small JSON API.

Only this computer can reach it, unless the owner lists other names in WHINE_HOSTS and sets a password."""
import base64
import hmac
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import analyze
import harvest
import scan
import store

STATIC = Path(__file__).resolve().parent / "static"
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}
MAX_BODY = 25_000_000


def ai_ready():
    """Whether the claude command is installed and has a login."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return bool(shutil.which("claude")) and bool(
        os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
        or (home / ".credentials.json").exists())


class Job:
    """The one scan that may run at a time."""

    def __init__(self):
        self.lock, self.running = threading.Lock(), False
        self.log, self.error, self.done, self.title = [], "", None, ""

    def start(self, title, work):
        with self.lock:
            if self.running:
                return False
            self.running, self.title, self.log, self.error, self.done = True, title, [], "", None
        threading.Thread(target=self._run, args=(work,), daemon=True).start()
        return True

    def _run(self, work):
        try:
            self.done = work(self.log.append)["id"]
        except scan.ScanError as e:
            self.error = str(e)
        except Exception as e:      # the page must hear about any failure, or it would wait forever
            self.error = f"Unexpected problem: {type(e).__name__}: {e}"
        finally:
            self.running = False

    def state(self):
        return {"running": self.running, "title": self.title, "log": self.log[-60:],
                "error": self.error, "done": self.done}


def save_uploads(files):
    """Keep uploaded text in data/uploads and return the paths. Never overwrites a different file."""
    folder, paths = store.DATA / "uploads", []
    for f in files:
        name = re.sub(r"[^\w. -]", "_", Path(str(f["name"])).name).lstrip(". ")[:100]
        if Path(name).suffix.lower() not in (".txt", ".md", ".html", ".htm", ".csv"):
            raise scan.ScanError("Only .txt, .md, .html and .csv files can be read.")
        folder.mkdir(parents=True, exist_ok=True)
        path, n = folder / name, 2
        while path.exists() and path.read_text(encoding="utf-8") != str(f["text"]):
            path, n = folder / f"{Path(name).stem}-{n}{Path(name).suffix}", n + 1
        path.write_text(str(f["text"]), encoding="utf-8")
        paths.append(path)
    return paths


DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class Weekly:
    """Starts the weekly AI scans listed under [auto] in config.toml, one after another."""

    def __init__(self, config, job):
        self.config, self.job, self.settings = config, job, config["auto"]
        if self.settings["day"].lower() not in DAYS or not 0 <= self.settings["hour"] <= 23:
            sys.exit("config.toml: [auto] day must be a weekday and hour must be from 0 to 23.")

    def last_slot(self, now):
        """The latest moment, up to now, at which the weekly scans should have started."""
        slot = now.replace(hour=self.settings["hour"], minute=0, second=0, microsecond=0)
        slot -= timedelta(days=(now.weekday() - DAYS.index(self.settings["day"].lower())) % 7)
        return slot if slot <= now else slot - timedelta(days=7)

    def check(self, now=None):
        now = now or datetime.now()
        for field in self.settings["ai_fields"][:5]:
            db, name = store.open_db(), f"weekly {scan.slug(field)}"
            try:
                saved = store.progress(db).get(name)
                if saved is None:           # a field just added waits for its first turn
                    store.set_progress(db, name, {"ran": now.isoformat()}, 0)
                    continue
                if datetime.fromisoformat(saved["cursor"]["ran"]) >= self.last_slot(now):
                    continue
                if self.job.running or not ai_ready():
                    return
                # Saved before starting: a crash must not spend the allowance twice.
                store.set_progress(db, name, {"ran": now.isoformat()}, 0)
                if not self.job.start(field, lambda say, field=field: scan.deep(
                        field, self.config, analyze.AI(self.config["ai"]), say=say)):
                    store.set_progress(db, name, saved["cursor"], 0)
                return
            finally:
                db.close()

    def run(self):
        while True:
            try:
                self.check()
            except Exception as e:
                print(f"! Weekly scan: {type(e).__name__}: {e}", flush=True)
            time.sleep(60)


def network_settings():
    """(other names this site may be opened by, password) from the environment. Refuses to run unprotected."""
    names = [h.strip().lower() for h in os.environ.get("WHINE_HOSTS", "").split(",") if h.strip()]
    password = os.environ.get("WHINE_PASSWORD", "")
    opened = os.environ.get("WHINE_BIND", "").strip() not in ("", "127.0.0.1", "localhost")
    if (names or opened) and len(password) < 10:
        sys.exit("The site is open to your network, so WHINE_PASSWORD in .env must have at least 10 characters.")
    if opened and not names:
        sys.exit("WHINE_BIND is set, so list the homelab's name or address in WHINE_HOSTS in .env.")
    return names, password


def handler(config, port, job, names=(), password=""):
    hosts = {f"{name}:{port}" for name in ("localhost", "127.0.0.1", *names)}

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "whine-tasting", ""

        def log_message(self, *args):
            pass

        def send(self, status, body, kind="application/json"):
            if kind == "application/json":
                body = json.dumps(body).encode()
            self.send_response(status)
            if status == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="Whine Tasting", charset="UTF-8"')
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                             "connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; "
                             "frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def known_host(self):
            # Another website can point its own name at this computer; its name gives it away.
            if (self.headers.get("Host") or "").lower() not in hosts:
                self.send(403, {"error": "This address is not listed. Open the site as localhost, or add the "
                                         "name you used to WHINE_HOSTS in .env."})
                return False
            if not password or self.signed_in():
                return True
            self.close_connection = True    # a refused upload may still be on its way
            self.send(401, {"error": "Sign in first."})
            return False

        def signed_in(self):
            kind, _, given = (self.headers.get("Authorization") or "").partition(" ")
            if kind.lower() != "basic":
                return False
            try:
                given = base64.b64decode(given, validate=True).partition(b":")[2]
            except ValueError:
                given = b""
            if hmac.compare_digest(given, password.encode()):
                return True
            time.sleep(1)                   # slows down guessing
            return False

        def do_GET(self):
            if not self.known_host():
                return
            path = self.path.split("?")[0]
            if path.startswith("/api/"):
                return self.api(path[5:])
            file = STATIC / (path.strip("/") or "index.html")
            if file.parent != STATIC or file.suffix not in TYPES or not file.is_file():
                return self.send(404, {"error": "Not found."})
            self.send(200, file.read_bytes(), TYPES[file.suffix])

        def api(self, path):
            db = store.open_db()
            try:
                found = None
                if path == "state":
                    found = {"scans": store.scans(db), "job": job.state(), "ai": ai_ready(),
                             "industries": [i["name"] for i in config["industries"]]}
                elif path == "job":
                    found = job.state()
                elif path == "library":
                    found = {"sources": store.library(db), "on": config["harvest"]["on"],
                             "services": harvest.status(db, config), "weekly": config["auto"]["ai_fields"][:5],
                             "when": f"{config['auto']['day'].capitalize()} at {config['auto']['hour']}:00"}
                elif path == "decisions":
                    found = store.decided(db)
                elif m := re.fullmatch(r"(scan|problem)/(\d{1,15})", path):
                    found = getattr(store, m[1])(db, int(m[2]))
                self.send(404 if found is None else 200, {"error": "Not found."} if found is None else found)
            finally:
                db.close()

        def do_POST(self):
            if not self.known_host():
                return
            if (self.headers.get("Origin") not in {f"http://{h}" for h in hosts}
                    or self.headers.get("Content-Type") != "application/json"):
                return self.send(403, {"error": "Requests must come from this site."})
            try:
                size = int(self.headers.get("Content-Length", ""))
                if not 0 <= size <= MAX_BODY:
                    self.close_connection = True
                    return self.send(413, {"error": "That is too large (25 MB at most)."})
                body = json.loads(self.rfile.read(size))
                if self.path == "/api/scan":
                    return self.start_scan(body)
                if self.path == "/api/decision":
                    db = store.open_db()
                    try:
                        store.decide(db, body["problem"], body["status"], body["reach"], body["know"],
                                     body["test"], body["notes"])
                    finally:
                        db.close()
                    return self.send(200, {"ok": True})
                self.send(404, {"error": "Not found."})
            except scan.ScanError as e:
                self.send(400, {"error": str(e)})
            except (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as e:
                self.send(400, {"error": f"That request could not be read: {e}"})

        def start_scan(self, body):
            if body["kind"] == "broad":
                started = job.start("All industries", lambda say: scan.broad(config, say=say))
            else:
                field = re.sub(r"\s+", " ", str(body["field"])).strip()[:100]
                if not field:
                    raise scan.ScanError("Type a field first.")
                terms = [t.strip()[:80] for t in str(body.get("terms", "")).split(",") if t.strip()][:20]
                use_ai = body.get("ai") is True
                if use_ai and not ai_ready():
                    raise scan.ScanError("AI is not set up. Turn it off, or add a Claude token (see README).")
                if job.running:
                    return self.send(409, {"error": "A scan is already running."})
                uploads = save_uploads(body.get("files", []))
                ai = analyze.AI(config["ai"]) if use_ai else None
                started = job.start(field, lambda say: scan.deep(
                    field, config, ai, terms, body.get("new_terms") is True, imports=uploads, say=say))
            self.send(202 if started else 409, {"ok": True} if started else {"error": "A scan is already running."})

    return Handler


def serve(config, port):
    names, password = network_settings()
    db = store.open_db()
    scan.adopt_earlier(db, config)
    db.close()
    job = Job()
    # Inside Docker this must listen to the container's network; compose.yaml decides who can reach it.
    server = ThreadingHTTPServer((os.environ.get("WHINE_HOST", "127.0.0.1"), port),
                                 handler(config, port, job, names, password))
    if config["harvest"]["on"]:
        harvest.Collector(config).start()
    if config["auto"]["ai_fields"]:
        threading.Thread(target=Weekly(config, job).run, daemon=True).start()
    print(f"Open http://{(names or ['localhost'])[0]}:{port}  (Ctrl+C stops it)", flush=True)
    server.serve_forever()
