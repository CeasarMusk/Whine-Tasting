import http.client
import json
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import analyze
import group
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
        with mock.patch.object(sources, "fetch", fetch), mock.patch.object(sources.time, "sleep"):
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
