import http.client
import base64
import json
import os
import sqlite3
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest import mock

import analyze
import group
import harvest
import whine
import scan
import sources
import store
import web
from sources import Post

RULES = tomllib.loads((Path(__file__).parent / "config.toml").read_text())["rules"]


def post(n, text, author=None, thread="t", source="hackernews"):
    return Post(source, str(n), thread, author or f"user{n}", "2026-01-02",
                f"https://example.com/{n}", "Title", text)


def lead(evidence, rating="strong", same_as=0):
    return {"problem": "p", "who": "w", "summary": "s", "reasons_it_could_fail": ["r"],
            "first_test": "f", "rating": rating, "same_as": same_as,
            "evidence": [{"post": p, "quote": q, "kind": k} for p, q, k in evidence]}


def check(evidence, numbered, promo=(), **kw):
    return analyze.check_leads({"leads": [lead(evidence, **kw)], "promotional_posts": list(promo)}, numbered)


class QuoteChecks(unittest.TestCase):
    def setUp(self):
        self.posts = {f"P{i}": post(i, f"We lost a client over invoice number {i}.", thread=str(i % 2))
                      for i in range(1, 7)}

    def quotes(self, numbers, kind="cost"):
        return [(f"P{i}", f"lost a client over invoice number {i}", kind) for i in numbers]

    def test_made_up_quote_is_removed(self):
        leads, removed = check(self.quotes([1]) + [("P2", "I would happily pay $500 for this", "pain")], self.posts)
        self.assertEqual(removed, 1)
        self.assertEqual(len(leads[0]["evidence"]), 1)

    def test_quote_from_wrong_or_missing_post_is_removed(self):
        leads, removed = check([("P2", "lost a client over invoice number 1", "pain"),
                                ("P99", "lost a client over invoice number 1", "pain")], self.posts)
        self.assertEqual((leads, removed), ([], 2))

    def test_curly_quotes_and_spacing_still_match(self):
        leads, _ = check([("P1", "it's a real\nnightmare for us", "pain")],
                         {"P1": post(1, "Honestly it’s a  real nightmare for us")})
        self.assertEqual(len(leads), 1)

    def test_rating_is_capped_by_number_of_people(self):
        for numbers, expected in (([1, 2], "weak"), ([1, 2, 3], "medium"), ([1, 2, 3, 4, 5], "strong")):
            self.assertEqual(check(self.quotes(numbers), self.posts)[0][0]["rating"], expected)

    def test_strong_needs_a_cost(self):
        self.assertEqual(check(self.quotes(range(1, 7), "pain"), self.posts)[0][0]["rating"], "medium")

    def test_one_person_posting_often_counts_once(self):
        same = {k: post(i, p.text, author="same") for i, (k, p) in enumerate(self.posts.items())}
        self.assertEqual(check(self.quotes(range(1, 7)), same)[0][0]["people"], 1)

    def test_promotion_and_counter_evidence_do_not_count(self):
        leads, _ = check(self.quotes([1, 2, 3]) + self.quotes([4], "against"), self.posts, promo=["P1"])
        self.assertEqual((leads[0]["people"], leads[0]["rating"]), (2, "weak"))

    def test_unknown_earlier_lead_is_ignored(self):
        self.assertEqual(check(self.quotes([1]), self.posts, same_as=42)[0][0]["same_as"], 0)

    def test_post_numbers_become_names(self):
        self.assertEqual(analyze._name_posts(["as P2 said"], self.posts), ["as user2 said"])


class Shortlist(unittest.TestCase):
    def test_rules(self):
        points, names = analyze.score(post(1, "It takes me hours, all in a spreadsheet"), RULES)
        self.assertEqual((points, names), (6, ["lost time", "workaround"]))
        self.assertEqual(analyze.score(post(2, "Nice weather today"), RULES), (0, []))

    def test_limits_and_best_first(self):
        posts = [post(i, "Nice weather") for i in range(50)] + [post(99, "I wasted days in a spreadsheet")]
        chosen = analyze.choose_posts(posts, RULES, {"max_posts": 3, "max_chars_per_post": 100,
                                                     "max_total_chars": 9999})
        self.assertEqual(len(chosen), 3)
        self.assertIn("99", [p.id for p in chosen])
        chosen = analyze.choose_posts(posts, RULES, {"max_posts": 99, "max_chars_per_post": 100,
                                                     "max_total_chars": 400})
        self.assertLessEqual(len(chosen), 2)

    def test_title_match_ignores_spaces(self):
        a, b = post(1, "x", thread="a"), post(2, "x", thread="b")
        a.terms, b.terms, b.title = {"SOC 2"}, {"SOC 2"}, "Getting SOC2 alone"
        self.assertEqual(analyze.rank_threads([a, b], RULES)[0], ("hackernews", "b"))


class Reading(unittest.TestCase):
    def test_rss_and_atom(self):
        rss = b"""<rss><channel><item><title>Quote &amp; run</title><link>https://f.com/1</link>
            <description>&lt;p&gt;Customers &lt;b&gt;ghost&lt;/b&gt; me&lt;/p&gt;</description>
            <pubDate>Tue, 06 Jan 2026 10:00:00 GMT</pubDate></item></channel></rss>"""
        p = sources.parse_feed(rss, "https://f.com/feed")[0]
        self.assertEqual((p.title, p.text, p.date, p.source),
                         ("Quote & run", "Customers ghost me", "2026-01-06", "rss:f.com"))
        atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>1</id><title>T</title>
            <link rel="alternate" href="https://f.com/2"/><author><name>Sam</name></author>
            <updated>2026-02-03T00:00:00Z</updated><summary>Body</summary></entry></feed>"""
        p = sources.parse_feed(atom, "https://f.com/feed")[0]
        self.assertEqual((p.author, p.url, p.date, p.text), ("Sam", "https://f.com/2", "2026-02-03", "Body"))

    def test_bad_feeds_are_refused(self):
        for body in (b"<html><p>no", b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>'):
            with self.assertRaises(sources.SourceError):
                sources.parse_feed(body, "https://f.com")

    def test_import(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.txt").write_text("author: Jo\nurl: https://r.com/1\nNo-shows cost me\n---\nSame here\n")
            Path(d, "b.html").write_text("<style>x{}</style><p>Late <b>payers</b></p><script>bad()</script>")
            Path(d, "c.png").write_bytes(b"\x89PNG")
            posts = sources.import_files(d)
            self.assertEqual([p.text for p in posts], ["No-shows cost me", "Same here", "Late payers"])
            self.assertEqual((posts[0].author, posts[0].url), ("Jo", "https://r.com/1"))
            self.assertEqual(len({p.person for p in posts}), 3)
        with self.assertRaises(sources.SourceError):
            sources.import_files("/no/such/place")

    def test_long_import_keeps_everything(self):
        text = "\n".join(f"line {i} " + "x" * 60 for i in range(100)) + "\n" + "y" * 3000
        pieces = list(sources._pieces(text))
        self.assertTrue(all(len(p) <= 1400 for p in pieces))
        self.assertEqual("".join(pieces).replace("\n", ""), text.replace("\n", ""))

    def test_refusals_are_not_retried_but_glitches_are(self):
        refusal = urllib.error.HTTPError("u", 403, "no", {}, None)
        with mock.patch.object(sources, "_read", side_effect=refusal) as read:
            with self.assertRaises(sources.SourceError):
                sources.fetch("https://f.com")
            self.assertEqual(read.call_count, 1)
        with mock.patch.object(sources, "_read", side_effect=[TimeoutError(), b"ok"]), \
                mock.patch.object(sources.time, "sleep"):
            self.assertEqual(sources.fetch("https://f.com"), b"ok")


class Memory(unittest.TestCase):
    def test_no_duplicates_and_history_links_runs(self):
        db = whine.open_db(":memory:")
        self.assertEqual(whine.save_posts(db, [post(1, "a"), post(2, "b")]), 2)
        self.assertEqual(whine.save_posts(db, [post(1, "a"), post(3, "c")]), 1)
        first = {**lead([]), "evidence": []}
        whine.save_leads(db, "tech", [first])
        self.assertEqual(whine.earlier_leads(db, "tech"), [{"number": 1, "problem": "p"}])
        whine.save_leads(db, "tech", [{**first, "same_as": 1}])
        self.assertEqual(db.execute("SELECT root FROM leads").fetchall(), [(1,), (1,)])
        self.assertEqual(whine.earlier_leads(db, "other"), [])


class AICommand(unittest.TestCase):
    def test_runs_without_tools_and_respects_limit(self):
        ai = analyze.AI({"max_calls": 1, "model": "m", "timeout_seconds": 5})
        done = mock.Mock(stdout=json.dumps({"is_error": False, "structured_output": {"a": 1}}), stderr="")
        with mock.patch.object(analyze.subprocess, "run", return_value=done) as run:
            self.assertEqual(ai.ask("s", "p", {}), {"a": 1})
            command = run.call_args[0][0]
            self.assertEqual(command[command.index("--tools") + 1], "")
            for flag in ("--strict-mcp-config", "--safe-mode", "--no-session-persistence"):
                self.assertIn(flag, command)
            with self.assertRaises(analyze.AIError):
                ai.ask("s", "p", {})


class Grouping(unittest.TestCase):
    SETTINGS = {"min_points": 2, "closeness": 0.18, "max_posts": 100, "max_problems": 10}

    def posts(self):
        late = [post(i, f"Another late invoice nightmare, customer {i} never paid me for the job.", thread=f"a{i}")
                for i in range(6)]
        keys = [post(i, f"Lost apartment keys again, the lockbox is broken and guest {i} hates it.", thread=f"b{i}")
                for i in range(10, 13)]
        return late + keys + [post(20, "Nice weather today")]

    def test_separate_problems_with_exact_quotes(self):
        posts = self.posts()
        found = group.problems(posts, RULES, ["late invoice", "lockbox"], self.SETTINGS)
        self.assertEqual([p["people"] for p in found], [6, 3])
        self.assertTrue(found[0]["problem"].startswith("Late invoice"))
        texts = [p.text for p in posts]
        for e in (e for p in found for e in p["evidence"]):
            self.assertTrue(any(e["quote"] in t for t in texts))

    def test_rules_never_rate_strong(self):
        found = group.problems(self.posts(), RULES, ["late invoice"], self.SETTINGS)
        self.assertEqual(found[0]["rating"], "medium")

    def test_one_person_is_not_a_problem(self):
        posts = [post(i, "Another late invoice nightmare, never paid", author="same") for i in range(5)]
        self.assertEqual(group.problems(posts, RULES, ["late invoice"], self.SETTINGS), [])

    def test_off_topic_posts_on_general_sites_are_left_out(self):
        far = "I hate that the train was late. " + "Completely unrelated words fill this space. " * 5 + "Invoice nightmare."
        posts = [post(i, far) for i in range(5)] + [post(i, far, source="forum:f.com") for i in range(5)]
        found = group.problems(posts, RULES, ["late invoice"], self.SETTINGS)
        self.assertEqual({e["thread"].split("/")[0] for p in found for e in p["evidence"]}, {"forum:f.com"})

    def test_quotes_keep_decimals(self):
        self.assertEqual(group._quote(post(1, "Hello there. It cost me $3.50 per order today. Bye."), RULES),
                         ("It cost me $3.50 per order today.", "cost"))

    def test_promotion_is_not_counted(self):
        posts = self.posts()[:6] + [post(30, "Late invoice nightmare, never paid. I built a tool for this.")]
        found = group.problems(posts, RULES, ["late invoice"], self.SETTINGS)
        self.assertEqual((found[0]["people"], sum(e["promo"] for e in found[0]["evidence"])), (6, 1))


class Forums(unittest.TestCase):
    LIST = {"topic_list": {"topics": [
        {"id": 1, "title": "Nice weather", "posts_count": 3, "last_posted_at": "2099-01-01T00:00:00Z"},
        {"id": 2, "title": "Guest damage nightmare", "posts_count": 3, "last_posted_at": "2099-01-01T00:00:00Z"},
        {"id": 3, "title": "Guest damage", "posts_count": 3, "last_posted_at": "2001-01-01T00:00:00Z"}]}}
    TOPIC = {"title": "Guest damage nightmare", "post_stream": {"posts": [
        {"id": 7, "username": "jo", "created_at": "2099-01-01T00:00:00Z", "cooked": "<p>They broke <b>it</b></p>",
         "post_number": 1, "post_type": 1},
        {"id": 8, "username": "system", "created_at": "2099-01-01T00:00:00Z", "cooked": "closed",
         "post_number": 2, "post_type": 3}]}}

    def read(self, robots):
        asked = []

        def fetch(url):
            asked.append(url)
            if url.endswith("robots.txt"):
                return robots
            return json.dumps(self.TOPIC if "/t/" in url else self.LIST).encode()
        with mock.patch.object(sources, "fetch", fetch), mock.patch.object(sources.time, "sleep"), \
                mock.patch.dict(sources._robots, clear=True):
            try:
                return sources.discourse("https://f.com/", 365, 1, lambda t: "damage" in t), asked
            except sources.SourceError as e:
                return e, asked

    def test_reads_best_recent_topic(self):
        posts, asked = self.read(b"User-agent: *\nDisallow: /search")
        self.assertEqual([(p.text, p.url, p.author) for p in posts], [("They broke it", "https://f.com/t/2/1", "jo")])
        self.assertIn("https://f.com/t/2.json", asked)

    def test_robots_txt_is_obeyed(self):
        error, asked = self.read(b"User-agent: *\nDisallow: /")
        self.assertIsInstance(error, sources.SourceError)
        self.assertEqual(asked, ["https://f.com/robots.txt"])

    def test_csv_export(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "c.csv").write_text("Date received,Issue,Consumer complaint narrative\n"
                                        "06/01/2026,Fees,The bank charged me twice and never answered\n06/02/2026,x,\n")
            posts = sources.import_files(d)
        self.assertEqual([(p.date, p.title, p.text) for p in posts],
                         [("2026-06-01", "Fees", "The bank charged me twice and never answered")])


class Collecting(unittest.TestCase):
    CONFIG = {"search": {"skip_titles": "who is hiring"}}

    def test_failed_source_is_skipped_and_others_continue(self):
        calls = []

        def bad():
            calls.append(1)
            raise sources.SourceError("HTTP 403")
        c = scan.Collector(self.CONFIG, lambda m: None)
        c.run({"a": [("A", "", bad), ("A", "", bad)], "b": [("B", "x", lambda: [post(1, "hello")])]})
        self.assertEqual((len(calls), len(c.found), c.warnings), (1, 1, ["A: HTTP 403"]))

    def test_daily_limit_stops_every_site_of_that_service(self):
        with mock.patch.object(sources, "fetch_json", side_effect=sources.SourceError("HTTP 400 too many requests")) as ask, \
                mock.patch.object(sources.time, "sleep"):
            c = scan.Collector(self.CONFIG, lambda m: None)
            c.run({"se": [(s, "", lambda s=s: sources.stackexchange_search("x", s, 9, 9)) for s in ("law", "diy")]})
            c.run({"se": [("diy", "", lambda: sources.stackexchange_search("x", "diy", 9, 9))]})
        self.assertEqual((ask.call_count, len(c.warnings)), (1, 1))

    def test_plan_without_ai(self):
        config = tomllib.loads((Path(__file__).parent / "config.toml").read_text())
        with tempfile.TemporaryDirectory() as d, mock.patch.object(store, "DATA", Path(d)):
            plan = scan.make_plan("landlords", config, None, say=lambda m: None)
            self.assertIn("late rent", plan["terms"])
            self.assertEqual(plan["forums"], ["https://community.avail.com"])
            self.assertEqual(scan.make_plan("x", config, None, ["a b"], say=print)["terms"], ["a b"])


class Website(unittest.TestCase):
    NASTY = "<img src=x onerror=alert(1)>"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(store, "DATA", Path(folder.name))
        patch.start()
        self.addCleanup(patch.stop)
        db = store.open_db()
        self.scan = store.save_scan(db, "deep", self.NASTY, {"warnings": []}, [("rules", "", {**lead([]), "evidence": []})])
        db.close()
        self.job = web.Job()
        self.server = web.ThreadingHTTPServer(("127.0.0.1", 0), None)
        self.port = self.server.server_address[1]
        self.server.RequestHandlerClass = web.handler({"industries": []}, self.port, self.job)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        send = {"Host": f"localhost:{self.port}", "Origin": f"http://localhost:{self.port}",
                "Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}}
        c.request("POST" if body is not None else "GET", path, None if body is None else json.dumps(body), send)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r.headers

    def test_other_websites_are_refused(self):
        self.assertEqual(self.call("/", Host="evil.com")[0], 403)
        choice = {"problem": 1, "status": "dropped", "reach": 1, "know": 1, "test": 1, "notes": ""}
        self.assertEqual(self.call("/api/decision", choice, Origin="https://evil.com")[0], 403)
        self.assertEqual(self.call("/api/decision", choice, Content_Type="text/plain")[0], 403)
        self.assertEqual(self.call("/api/decision", choice)[0], 200)

    def test_only_static_files_are_served(self):
        self.assertEqual(self.call("/")[0], 200)
        for path in ("/../config.toml", "/..%2fconfig.toml", "//etc/passwd", "/.env", "/static", "/%00"):
            self.assertEqual(self.call(path)[0], 404, path)

    def test_hostile_text_stays_data_and_scripts_are_limited(self):
        status, data, headers = self.call(f"/api/scan/{self.scan}")
        self.assertEqual((status, json.loads(data)["field"]), (200, self.NASTY))
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        code = "".join((web.STATIC / f).read_text() for f in ("app.js", "charts.js"))
        for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(risky, code)

    def test_decisions(self):
        choice = {"problem": 1, "status": "interested", "reach": 4, "know": 0, "test": 5, "notes": "call Sam"}
        self.assertEqual(self.call("/api/decision", choice)[0], 200)
        self.assertEqual(json.loads(self.call("/api/decisions")[1])[0]["decision"]["notes"], "call Sam")
        for bad in ({"reach": 9}, {"status": "maybe"}, {"problem": 99}):
            self.assertEqual(self.call("/api/decision", {**choice, **bad})[0], 400, bad)

    def test_bad_requests_get_an_answer(self):
        self.assertEqual(self.call("/api/scan", {"kind": "deep", "field": " "})[0], 400)
        self.assertEqual(self.call("/api/scan", [])[0], 400)
        self.assertEqual(self.call("/api/scan/99")[0], 404)

    def test_failed_scan_reports_and_frees_the_slot(self):
        def fail(say):
            raise scan.ScanError("Nothing was collected.")
        self.assertTrue(self.job.start("x", fail))
        for _ in range(100):
            if not self.job.running:
                break
            time.sleep(0.01)
        self.assertEqual((self.job.running, self.job.error), (False, "Nothing was collected."))

    def test_uploads_cannot_leave_the_folder_or_overwrite(self):
        a, = web.save_uploads([{"name": "../../evil.txt", "text": "one"}])
        b, = web.save_uploads([{"name": "evil.txt", "text": "two"}])
        self.assertEqual((a.parent, a.read_text(), b.read_text()), (store.DATA / "uploads", "one", "two"))
        with self.assertRaises(scan.ScanError):
            web.save_uploads([{"name": "x.py", "text": ""}])


class FirstStart(unittest.TestCase):
    def test_old_results_are_copied_not_moved(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / "terms").mkdir()
            (home / "terms" / "tech.json").write_text("{}")
            whine.open_db(home / "painfinder.db").close()
            before = (home / "painfinder.db").read_bytes()
            with mock.patch.object(store, "HOME", home), mock.patch.object(store, "DATA", home / "data"):
                store.prepare()
                (home / "data" / "terms" / "tech.json").write_text("changed")
                store.prepare()
            self.assertEqual((home / "painfinder.db").read_bytes(), before)
            self.assertEqual((home / "terms" / "tech.json").read_text(), "{}")
            self.assertEqual((home / "data" / "terms" / "tech.json").read_text(), "changed")


class Library(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "x.db"

    def test_old_database_is_upgraded_and_backed_up(self):
        old = sqlite3.connect(self.path)
        old.execute("CREATE TABLE posts (source TEXT, id TEXT, thread TEXT, author TEXT, date TEXT, url TEXT, "
                    "title TEXT, text TEXT, PRIMARY KEY (source, id))")
        old.execute("INSERT INTO posts VALUES ('hackernews','1','t','a','2026-01-01','u','T','late invoices')")
        old.commit()
        old.close()
        for _ in range(2):
            db = store.open_db(self.path)
            self.addCleanup(db.close)
            self.assertEqual([p.id for p in store.search_posts(db, ["late invoice"])], ["1"])
        copy = sqlite3.connect(self.path.with_name("before-library.db"))
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("SELECT id FROM posts").fetchall(), [("1",)])

    def test_search_treats_everything_as_plain_words(self):
        db = store.open_db(":memory:")
        store.save_posts(db, [post(1, "the invoice was late"), post(2, "nothing here")])
        for term in ('"', "NEAR(", "title:x", "a* OR", "_", "", "'; DROP TABLE posts", "-"):
            store.search_posts(db, [term])
        self.assertEqual(len(store.search_posts(db, ["late invoices", '"'])), 1)

    def test_only_fitting_places_are_used(self):
        db = store.open_db(":memory:")
        store.save_posts(db, [post(1, "late rent", source="reddit:Landlord"), post(2, "late rent", source="reddit:HVAC"),
                              post(3, "late rent")])
        config = tomllib.loads((Path(__file__).parent / "config.toml").read_text())
        def found(name, strict=False):
            return {p.id for p in scan.from_library(db, name, ["late rent"], config, strict)}
        self.assertEqual(found("landlords"), {"1", "3"})
        self.assertEqual(found("zebras"), {"1", "2", "3"})
        self.assertEqual(found("zebras", True), {"3"})

    def test_one_redditor_is_one_person(self):
        self.assertEqual(post(1, "x", "jo", source="reddit:a").person, post(2, "x", "jo", source="reddit:b").person)


class Harvest(unittest.TestCase):
    CONFIG = {"search": {"max_stackexchange_sites": 3, "stackexchange_max_age_days": 1825}, "industries": [],
              "rules": RULES, "group": {"min_points": 2},
              "harvest": {"days_back": 730, "check_again_hours": 6, "stackexchange_keep": 150,
                          "stackexchange_keep_with_key": 500, "forum_pages": 100, "forum_gap_seconds": 3,
                          "comments_after_days": 3}}
    NOW = 1_800_000_000

    def setUp(self):
        self.db = store.open_db(":memory:")
        self.c = harvest.Collector(self.CONFIG)
        for patch in (mock.patch.object(sources.time, "sleep"), mock.patch.object(sources, "se_left", None),
                      mock.patch.dict(sources._next, clear=True), mock.patch.dict(sources._robots, clear=True),
                      mock.patch.dict(os.environ)):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("STACKEXCHANGE_KEY", None)

    def test_sweep_reads_everything_once_and_survives_restarts(self):
        # 25 posts, many of them in the same second, on pages of 4
        written = {n: self.NOW - 100 - n // 3 for n in range(25)}

        def page(term, since, before, size=4):
            hits = sorted((n for n, t in written.items() if since <= t < before), key=lambda n: -written[n])[:size]
            return [post(n, "x") for n in hits], [written[n] for n in hits], len(hits) >= size
        job = harvest.Job("hackernews x", "Hacker News", self.c._hackernews("x"))
        with mock.patch.object(sources, "hackernews_page", page):
            steps = 0
            while "before" in (store.progress(self.db).get(job.name) or {"cursor": {"before": 1}})["cursor"]:
                self.c = harvest.Collector(self.CONFIG)      # as after a restart
                self.c.step(self.db, [job], self.NOW + steps)
                steps += 1
                self.assertLess(steps, 60)
            self.assertEqual(len(store.all_posts(self.db)), 25)
            written[99] = self.NOW + 50
            self.assertGreater(self.c.step(self.db, [job], self.NOW + 60), 3600)      # caught up: rests
            self.c.step(self.db, [job], self.NOW + 7 * 3600)
        self.assertEqual(len(store.all_posts(self.db)), 26)

    def test_dead_service_waits_longer_each_time_and_others_go_on(self):
        ran = []

        def dead(db, cursor, now):
            ran.append("dead")
            raise sources.SourceError("HTTP 500", 500)

        def fine(db, cursor, now):
            ran.append("fine")
            return harvest.Step({}, 60)
        jobs = [harvest.Job("a1", "A", dead), harvest.Job("a2", "A", dead), harvest.Job("b", "B", fine)]
        now, waits = self.NOW, []
        for _ in range(3):
            self.c.step(self.db, jobs, now)
        self.assertEqual(ran, ["dead", "fine"])
        for _ in range(8):
            when = store.progress(self.db)["service A"]["next_run"]
            waits.append(when - now)
            now = when
            self.c.step(self.db, jobs[:2], now)
        self.assertEqual(waits[:3], [900, 1800, 3600])
        self.assertEqual(waits[-1], 6 * 3600)

    def test_wait_named_by_the_site_is_kept(self):
        def limited(db, cursor, now):
            raise sources.SourceError("HTTP 429", 429, 5000)
        self.c.step(self.db, [harvest.Job("a", "A", limited)], self.NOW)
        self.assertEqual(store.progress(self.db)["service A"]["next_run"], self.NOW + 5000)

    def test_missing_page_only_stops_its_own_job(self):
        def missing(db, cursor, now):
            raise sources.SourceError("HTTP 404", 404)
        self.c.step(self.db, [harvest.Job("a", "A", missing)], self.NOW)
        self.assertNotIn("service A", store.progress(self.db))
        self.assertEqual(store.progress(self.db)["a"]["failures"], 1)

    def test_stackexchange_reserve_and_key(self):
        asked = []

        def reply(url, params=None):
            asked.append(params)
            return {"items": [], "quota_remaining": 150}
        job = harvest.Job("stackexchange law x", "Stack Exchange", self.c._questions("law", "x"))
        with mock.patch.object(sources, "fetch_json", reply):
            self.c.step(self.db, [job], self.NOW)
            self.c.step(self.db, [job], self.NOW + 2 * 86400)
            self.assertEqual(len(asked), 1)
            self.assertIn("keeping 150", store.progress(self.db)["service Stack Exchange"]["message"])
            os.environ["STACKEXCHANGE_KEY"] = "k"
            sources.stackexchange_page("x", "law", 0, 1)
        self.assertEqual((asked[0].get("key"), asked[1]["key"]), (None, "k"))

    def test_reddit_through_the_archive(self):
        old, new = self.NOW - 10 * 86400, self.NOW - 3600
        listing = {"data": [
            {"id": "n", "author": "ann", "created_utc": new, "title": "A &amp; B", "num_comments": 0,
             "selftext": "I waste 5 hours a week, a nightmare"},
            {"id": "o", "author": "bob", "created_utc": old, "title": "t", "num_comments": 4,
             "selftext": "They overcharged me again"},
            {"id": "z", "author": "cy", "created_utc": old, "title": "t", "num_comments": 0, "selftext": "They overcharged me"},
            {"id": "q", "author": "di", "created_utc": old, "title": "t", "num_comments": 9, "selftext": "Nice day"},
            {"id": "r", "author": "x", "created_utc": old, "title": "t", "num_comments": 9, "selftext": "[removed]"}]}
        tree = {"data": [{"kind": "t1", "data": {"id": "c1", "author": "eve", "created_utc": old, "body": "Same here",
                          "replies": {"kind": "Listing", "data": {"children": [
                              {"kind": "t1", "data": {"id": "c2", "author": "[deleted]", "created_utc": old, "body": "gone", "replies": ""}},
                              {"kind": "t1", "data": {"id": "c3", "author": "flo", "created_utc": old, "body": "Me too", "replies": ""}},
                              {"kind": "more", "data": {"children": ["c4"]}}]}}}}]}
        with mock.patch.object(sources, "fetch_json", lambda url, p=None: tree if "tree" in url else listing):
            self.c.step(self.db, [harvest.Job("reddit posts Plumbing", "R", self.c._reddit("Plumbing"))], self.NOW)
            self.assertEqual({p.id for p in store.all_posts(self.db)}, {"n", "o", "z", "q"})
            self.assertEqual([t for _, t, _ in store.waiting_threads(self.db, "reddit:Plumbing", self.NOW, 9)], ["o"])
            self.assertEqual(len(store.waiting_threads(self.db, "reddit:Plumbing", self.NOW + 5 * 86400, 9)), 2)
            self.c.step(self.db, [harvest.Job("reddit comments Plumbing", "R", self.c._comments("Plumbing"))], self.NOW)
        found = {p.id: p for p in store.all_posts(self.db)}
        self.assertEqual(set(found), {"n", "o", "z", "q", "c1", "c3"})
        self.assertEqual((found["n"].title, found["c3"].thread), ("A & B", "o"))
        self.assertEqual(found["c3"].url, "https://www.reddit.com/comments/o/_/c3/")

    def test_archive_error_reply_is_a_failure(self):
        with mock.patch.object(sources, "fetch_json", return_value={"data": None, "error": "Technical difficulties"}):
            with self.assertRaisesRegex(sources.SourceError, "Technical"):
                sources.reddit_page("x", 0, 1)

    def test_forum_topic_is_read_again_only_when_it_changed(self):
        topic = ("forum:f.com", "7", "2026-01-01", 0, {"title": "t"})
        store.save_step(self.db, "j", {}, 0, (), [topic])
        store.save_step(self.db, "j", {}, 0, (), (), [("forum:f.com", "7")])
        store.save_step(self.db, "j", {}, 0, (), [topic])
        self.assertEqual(store.waiting_threads(self.db, "forum:f.com", 1, 9), [])
        store.save_step(self.db, "j", {}, 0, (), [("forum:f.com", "7", "2026-02-01", 0, {"title": "t"})])
        self.assertEqual(len(store.waiting_threads(self.db, "forum:f.com", 1, 9)), 1)


class Weekly(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (mock.patch.object(store, "DATA", Path(folder.name)), mock.patch.object(web, "ai_ready", return_value=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.job = mock.Mock(running=False)

    def weekly(self):
        return web.Weekly({"ai": {}, "auto": {"ai_fields": ["Tax"], "day": "sunday", "hour": 3}}, self.job)

    def test_runs_once_a_week_even_after_restarts(self):
        for when, starts in (("2027-01-01T12:00", 0), ("2027-01-03T02:59", 0), ("2027-01-03T03:00", 1),
                             ("2027-01-03T03:01", 1), ("2027-01-09T23:00", 1), ("2027-01-11T08:00", 2)):
            self.weekly().check(datetime.fromisoformat(when))
            self.assertEqual(self.job.start.call_count, starts, when)

    def test_waits_for_a_running_scan(self):
        self.weekly().check(datetime(2027, 1, 1))
        self.job.running = True
        self.weekly().check(datetime(2027, 1, 3, 4))
        self.job.running = False
        self.weekly().check(datetime(2027, 1, 3, 5))
        self.assertEqual(self.job.start.call_count, 1)


class Network(Website):
    """Everything the website does must also hold behind the password."""
    GOOD = "Basic " + base64.b64encode(b"me:long password").decode()

    def setUp(self):
        super().setUp()
        self.server.RequestHandlerClass = web.handler({"industries": []}, self.port, self.job, ["home.lan"], "long password")

    def call(self, path, body=None, **headers):
        return super().call(path, body, **{"Authorization": self.GOOD, **headers})

    def test_password_is_needed_everywhere(self):
        wrong = "Basic " + base64.b64encode(b"me:wrong").decode()
        with mock.patch.object(web.time, "sleep"):
            for given in ("", "Basic", "Basic !!!", "Bearer x", wrong):
                for path, body in (("/", None), ("/app.js", None), ("/api/state", None), ("/api/scan", {"kind": "broad"})):
                    status, _, headers = self.call(path, body, Authorization=given)
                    self.assertEqual(status, 401, (given, path))
                    self.assertIn("Basic", headers["WWW-Authenticate"])

    def test_listed_name_works_and_others_do_not(self):
        self.assertEqual(self.call("/", Host=f"Home.lan:{self.port}")[0], 200)
        self.assertEqual(self.call("/", Host=f"other.lan:{self.port}")[0], 403)

    def test_refuses_to_start_unprotected(self):
        for settings in ({"WHINE_HOSTS": "home.lan"}, {"WHINE_BIND": "0.0.0.0"}, {"WHINE_HOSTS": "a", "WHINE_PASSWORD": "short"},
                         {"WHINE_BIND": "0.0.0.0", "WHINE_PASSWORD": "long password"}):
            with mock.patch.dict(os.environ, settings, clear=True), self.assertRaises(SystemExit):
                web.network_settings()
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(web.network_settings(), ([], ""))


class Reporting(unittest.TestCase):
    PLAN = {"groups": [], "terms": ["x"], "sites": []}

    def test_empty_result_says_so(self):
        text = whine.report("f", self.PLAN, [], ["HN: down"], [], 0, [])
        self.assertIn("No strong lead", text)
        self.assertIn("HN: down", text)

    def test_outside_text_cannot_add_links(self):
        self.assertEqual(whine.md("[x](http://a)\n# hi <b>"), r"\[x\](http://a) \# hi \<b\>")


if __name__ == "__main__":
    unittest.main()
