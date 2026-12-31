"""Saved results: one SQLite file in data/, shared by the website and the commands."""
import json
import os
import shutil
import sqlite3
from datetime import date, datetime
from pathlib import Path

from sources import Post

HOME = Path(__file__).resolve().parent
DATA = Path(os.environ.get("WHINE_DATA") or HOME / "data")
DB = """
CREATE TABLE IF NOT EXISTS posts (source TEXT, id TEXT, thread TEXT, author TEXT, date TEXT,
    url TEXT, title TEXT, text TEXT, PRIMARY KEY (source, id));
CREATE TABLE IF NOT EXISTS leads (number INTEGER PRIMARY KEY, root INTEGER, field TEXT, day TEXT,
    problem TEXT, rating TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS scans (id INTEGER PRIMARY KEY, kind TEXT, field TEXT, time TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS problems (id INTEGER PRIMARY KEY, scan INTEGER, made_by TEXT, industry TEXT,
    problem TEXT, rating TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS decisions (problem INTEGER PRIMARY KEY, status TEXT, reach INTEGER,
    know INTEGER, test INTEGER, notes TEXT, updated TEXT);
"""
STATUSES = ("interested", "interviewing", "dropped")


def prepare():
    """Create data/. The first time, copy results from before the website; the originals stay put."""
    DATA.mkdir(parents=True, exist_ok=True)
    for name in ("terms", "reports"):
        if not (DATA / name).exists():
            if (HOME / name).is_dir() and HOME / name != DATA / name:
                shutil.copytree(HOME / name, DATA / name)
            else:
                (DATA / name).mkdir()
    if not (DATA / "painfinder.db").exists() and (HOME / "painfinder.db").is_file():
        shutil.copy2(HOME / "painfinder.db", DATA / "painfinder.db")


def open_db(path=None):
    db = sqlite3.connect(path or DATA / "painfinder.db", timeout=30)
    db.executescript(DB)
    return db


def save_posts(db, posts):
    """Store posts and return how many were new."""
    before = db.total_changes
    with db:
        db.executemany("INSERT OR IGNORE INTO posts VALUES (?,?,?,?,?,?,?,?)",
                       [(p.source, p.id, p.thread, p.author, p.date, p.url, p.title, p.text)
                        for p in posts])
    return db.total_changes - before


def all_posts(db):
    return [Post(*row) for row in db.execute(
        "SELECT source, id, thread, author, date, url, title, text FROM posts")]


def save_leads(db, field, leads):
    with db:
        for lead in leads:
            cur = db.execute("INSERT INTO leads (root, field, day, problem, rating, data) VALUES (?,?,?,?,?,?)",
                             (lead["same_as"], field, date.today().isoformat(), lead["problem"],
                              lead["rating"], json.dumps(lead)))
            if not lead["same_as"]:
                db.execute("UPDATE leads SET root = number WHERE number = ?", (cur.lastrowid,))


def earlier_leads(db, field):
    rows = db.execute("SELECT number, problem FROM leads WHERE root = number AND field = ? "
                      "ORDER BY number DESC LIMIT 40", (field,))
    return [{"number": n, "problem": p} for n, p in rows]


def save_scan(db, kind, field, data, problems):
    """problems: list of (made_by, industry, lead). Returns the scan's number."""
    with db:
        scan = db.execute("INSERT INTO scans (kind, field, time, data) VALUES (?,?,?,?)",
                          (kind, field, datetime.now().strftime("%Y-%m-%d %H:%M"), json.dumps(data))).lastrowid
        db.executemany("INSERT INTO problems (scan, made_by, industry, problem, rating, data) VALUES (?,?,?,?,?,?)",
                       [(scan, by, industry, lead["problem"], lead["rating"], json.dumps(lead))
                        for by, industry, lead in problems])
    return scan


def scans(db):
    return [{"id": i, "kind": k, "field": f, "time": t} for i, k, f, t in
            db.execute("SELECT id, kind, field, time FROM scans ORDER BY id DESC")]


PROBLEM = """SELECT p.id, p.scan, p.made_by, p.industry, p.data, s.field, s.kind, s.time,
    d.status, d.reach, d.know, d.test, d.notes FROM problems p JOIN scans s ON s.id = p.scan
    LEFT JOIN decisions d ON d.problem = p.id """


def _problem(row):
    number, scan, by, industry, data, field, kind, time, status, reach, know, test, notes = row
    return {**json.loads(data), "id": number, "scan": scan, "made_by": by, "industry": industry,
            "field": field, "kind": kind, "time": time,
            "decision": {"status": status or "", "reach": reach or 0, "know": know or 0,
                         "test": test or 0, "notes": notes or ""}}


def scan(db, number):
    row = db.execute("SELECT id, kind, field, time, data FROM scans WHERE id = ?", (number,)).fetchone()
    if row is None:
        return None
    found = [_problem(r) for r in db.execute(PROBLEM + "WHERE p.scan = ? ORDER BY p.id", (number,))]
    return {**json.loads(row[4]), "id": row[0], "kind": row[1], "field": row[2], "time": row[3],
            "problems": found}


def problem(db, number):
    row = db.execute(PROBLEM + "WHERE p.id = ?", (number,)).fetchone()
    return _problem(row) if row else None


def decided(db):
    return [_problem(r) for r in db.execute(PROBLEM + "WHERE d.status != '' ORDER BY d.updated DESC")]


def decide(db, number, status, reach, know, test, notes):
    """Save the owner's own view of a problem. An empty status takes it off the list but keeps the notes."""
    if status and status not in STATUSES or not all(type(n) is int and 0 <= n <= 5 for n in (reach, know, test)):
        raise ValueError("unknown status or score")
    if problem(db, number) is None:
        raise ValueError("no such problem")
    with db:
        db.execute("INSERT OR REPLACE INTO decisions VALUES (?,?,?,?,?,?,?)",
                   (number, status, reach, know, test, str(notes)[:5000], datetime.now().isoformat()))
