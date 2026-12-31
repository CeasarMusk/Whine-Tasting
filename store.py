"""Saved results: one SQLite file in data/, shared by the website and the commands."""
import json
import os
import re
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
CREATE TABLE IF NOT EXISTS progress (job TEXT PRIMARY KEY, cursor TEXT, next_run REAL, failures INTEGER,
    message TEXT);
CREATE TABLE IF NOT EXISTS threads_todo (source TEXT, thread TEXT, version TEXT, ready REAL, info TEXT,
    done INTEGER, PRIMARY KEY (source, thread));
CREATE INDEX IF NOT EXISTS threads_waiting ON threads_todo (source, done, ready);
CREATE TABLE IF NOT EXISTS arrivals (day TEXT, source TEXT, posts INTEGER, PRIMARY KEY (day, source));
"""
# The search index reads its text from the posts table by rowid. Never run VACUUM on this database:
# it can renumber the rows and leave the index pointing at the wrong posts.
INDEX = """
CREATE VIRTUAL TABLE posts_index USING fts5(title, text, content='posts', tokenize='porter unicode61');
CREATE TRIGGER posts_added AFTER INSERT ON posts BEGIN
    INSERT INTO posts_index (rowid, title, text) VALUES (new.rowid, new.title, new.text); END;
INSERT INTO posts_index (posts_index) VALUES ('rebuild');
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


def _indexed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name = 'posts_index'").fetchone()


def _backup(db, path):
    """Copy the database before its first upgrade. An existing copy is never replaced."""
    copy = Path(path).with_name("before-library.db")
    if copy.exists():
        return
    part = copy.with_suffix(".part")
    part.unlink(missing_ok=True)
    out = sqlite3.connect(part)
    try:
        db.backup(out)
    finally:
        out.close()
    part.replace(copy)


def open_db(path=None):
    path = path or DATA / "painfinder.db"
    db = sqlite3.connect(path, timeout=60)
    if not _indexed(db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'posts'").fetchone() \
                and db.execute("SELECT 1 FROM posts").fetchone():
            _backup(db, path)
        db.execute("PRAGMA journal_mode = WAL")     # lets scans read while the collector writes
        db.executescript(DB)
        db.execute("BEGIN IMMEDIATE")
        try:
            if not _indexed(db):                    # another connection may have been faster
                for statement in re.split(r";\n(?=CREATE|INSERT INTO posts_index \(posts_index)", INDEX.strip()):
                    db.execute(statement)
            db.commit()
        except BaseException:
            db.rollback()
            raise
    db.executescript(DB)
    return db


# ---- Posts ----------------------------------------------------------------

def _insert(db, posts):
    """Add posts inside the caller's transaction and return how many were new."""
    groups, new = {}, 0
    for p in posts:
        groups.setdefault(p.source, []).append(
            (p.source, p.id, p.thread, p.author, p.date, p.url, p.title, p.text))
    for source, rows in groups.items():
        # rowcount, not total_changes: that one also counts what the index trigger writes
        added = db.executemany("INSERT OR IGNORE INTO posts VALUES (?,?,?,?,?,?,?,?)", rows).rowcount
        if added:
            db.execute("INSERT INTO arrivals VALUES (?,?,?) ON CONFLICT DO UPDATE SET posts = posts + excluded.posts",
                       (date.today().isoformat(), source, added))
            new += added
    return new


def save_posts(db, posts):
    """Store posts and return how many were new."""
    with db:
        return _insert(db, posts)


def search_posts(db, terms, since="", limit=3000):
    """Newest saved posts that mention any of the terms. Each term gets an equal share of the limit."""
    found = {}
    for term in terms:
        words = re.findall(r"\w+", term)
        if not words:
            continue
        # Quoted words are plain text to FTS5, so nothing typed by a person can act as search syntax.
        quoted = " ".join(f'"{w}"' for w in words)
        rows = db.execute(
            """SELECT p.source, p.id, p.thread, p.author, p.date, p.url, p.title, p.text
               FROM posts_index i JOIN posts p ON p.rowid = i.rowid
               WHERE posts_index MATCH ? AND (p.date >= ? OR p.date = '') ORDER BY p.date DESC LIMIT ?""",
            (f"NEAR({quoted}, 8)" if len(words) > 1 else quoted, since, max(1, limit // len(terms))))
        for row in rows:
            post = Post(*row)
            found.setdefault(post.key, post)
    return list(found.values())


def library(db):
    """What has been saved: posts per source, and how many of them arrived today."""
    today = dict(db.execute("SELECT source, posts FROM arrivals WHERE day = ?", (date.today().isoformat(),)))
    return [{"source": s, "posts": n, "today": today.get(s, 0)}
            for s, n in db.execute("SELECT source, count(*) FROM posts GROUP BY source ORDER BY 2 DESC")]


# ---- The collector's memory -----------------------------------------------

def progress(db):
    return {job: {"cursor": json.loads(cursor), "next_run": when, "failures": failures, "message": message}
            for job, cursor, when, failures, message in db.execute("SELECT * FROM progress")}


def _set_progress(db, job, cursor, next_run, failures=0, message=""):
    db.execute("INSERT OR REPLACE INTO progress VALUES (?,?,?,?,?)",
               (job, json.dumps(cursor), next_run, failures, message))


def set_progress(db, job, cursor, next_run, failures=0, message=""):
    with db:
        _set_progress(db, job, cursor, next_run, failures, message)


def save_step(db, job, cursor, next_run, posts=(), todo=(), finished=()):
    """Save one page of results and the place reached together, so a crash can lose neither.

    todo: (source, thread, version, ready, info). A thread already read is queued again only when its
    version changed. finished: (source, thread) pairs that have been read.
    """
    with db:
        new = _insert(db, posts)
        db.executemany("""INSERT INTO threads_todo VALUES (?,?,?,?,?,0) ON CONFLICT DO UPDATE
            SET version = excluded.version, ready = excluded.ready, info = excluded.info, done = 0
            WHERE version != excluded.version""",
                       [(s, t, v, ready, json.dumps(info)) for s, t, v, ready, info in todo])
        db.executemany("UPDATE threads_todo SET done = 1 WHERE source = ? AND thread = ?", finished)
        _set_progress(db, job, cursor, next_run)
    return new


def waiting_threads(db, source, now, limit):
    """Threads due to be read, newest first."""
    return [(s, t, json.loads(info)) for s, t, info in db.execute(
        """SELECT source, thread, info FROM threads_todo WHERE source = ? AND done = 0 AND ready <= ?
           ORDER BY ready DESC LIMIT ?""", (source, now, limit))]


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
