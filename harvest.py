"""The collector: slowly fills the library in the background, one page at a time, around the clock."""
import json
import threading
import time
from collections import namedtuple

import analyze
import scan
import sources
import store

DAY = 86400
# name: what the page calls it. service: jobs that share one site, and wait together when it fails.
# step(db, cursor, now) does one small piece of work and returns a Step.
Job = namedtuple("Job", "name service step")
Step = namedtuple("Step", "cursor wait posts todo finished", defaults=((), (), ()))


def _sweep(fetch, cursor, now, since, poll):
    """Read one page backwards in time. fetch(since, before) returns (posts, times, more, ...).

    A sweep goes from now back to where the last finished sweep began, so the first one reads the whole
    history and later ones only what is new. The cursor makes it possible to stop anywhere."""
    floor, before, top = cursor.get("floor", since), cursor.get("before", now), cursor.get("top", now)
    posts, times, more, *extra = fetch(floor, before)
    if more and times:
        # One second is kept in common, because posts from the same second can fall on either page.
        oldest = min(times) + 1
        return {"floor": floor, "before": oldest if oldest < before else before - 1, "top": top}, 0, posts, extra
    # Look back an extra day next time: sites can be late to list a post.
    return {"floor": max(since, top - DAY)}, poll, posts, extra


class Collector:
    def __init__(self, config, open_db=None):
        self.config, self.settings = config, config["harvest"]
        self.open_db = open_db or store.open_db
        self.stop = threading.Event()

    # ---- What to collect --------------------------------------------------

    def _wanted(self):
        """Search terms, and (site, term) pairs for Stack Exchange: every industry plus fields already scanned."""
        terms, pairs = {}, {}
        for i in self.config["industries"]:
            for t in i["terms"]:
                terms[t] = pairs[(i["site"], t)] = None
        for file in sorted((store.DATA / "terms").glob("*.json")):
            try:
                plan = json.loads(file.read_text())
                for t in plan["terms"][:15]:
                    terms[str(t)] = None
                    for site in plan["sites"][:self.config["search"]["max_stackexchange_sites"]]:
                        pairs[(str(site), str(t))] = None
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return list(terms), list(pairs)

    def jobs(self):
        terms, pairs = self._wanted()
        found = [Job(f"hackernews {t}", "Hacker News", self._hackernews(t)) for t in terms]
        found += [Job(f"stackexchange {s} {t}", "Stack Exchange", self._questions(s, t)) for s, t in pairs]
        found += [Job(f"stackexchange answers {s}", "Stack Exchange", self._answers(s))
                  for s in dict.fromkeys(s for s, _ in pairs)]
        for f in self.config.get("forums", []):
            host = scan._host(f["url"])
            found += [Job(f"forum topics {host}", f"Forum {host}", self._topics(f["url"])),
                      Job(f"forum posts {host}", f"Forum {host}", self._topic(f["url"], host))]
        for s in self.config.get("subreddits", []):
            found += [Job(f"reddit posts {s['name']}", "Reddit (Arctic Shift)", self._reddit(s["name"])),
                      Job(f"reddit comments {s['name']}", "Reddit (Arctic Shift)", self._comments(s["name"]))]
        return found

    @property
    def _poll(self):
        return self.settings["check_again_hours"] * 3600

    def _since(self, now):
        return int(now - self.settings["days_back"] * DAY)

    def _older(self, now):
        return int(now - self.config["search"]["stackexchange_max_age_days"] * DAY)

    def _hackernews(self, term):
        def step(db, cursor, now):
            cursor, wait, posts, _ = _sweep(lambda a, b: sources.hackernews_page(term, a, b),
                                            cursor, int(now), self._since(now), self._poll)
            return Step(cursor, wait, posts)
        return step

    def _questions(self, site, term):
        def step(db, cursor, now):
            self._keep_reserve()
            cursor, wait, posts, (answered,) = _sweep(
                lambda a, b: sources.stackexchange_page(term, site, a, b), cursor, int(now), self._older(now),
                max(self._poll, DAY))
            return Step(cursor, wait, posts,
                        [(f"stackexchange:{site}", q, n, now, info) for q, n, info in answered])
        return step

    def _answers(self, site):
        def step(db, cursor, now):
            batch = store.waiting_threads(db, f"stackexchange:{site}", now, 100)
            if not batch:
                return Step({}, 600)
            self._keep_reserve()
            return Step({}, 0, sources.stackexchange_answers(site, {t: info for _, t, info in batch}), (),
                        [(s, t) for s, t, _ in batch])
        return step

    def _keep_reserve(self):
        """Leave some of the daily Stack Exchange requests for scans that a person starts."""
        keep = self.settings["stackexchange_keep_with_key" if sources.os.environ.get("STACKEXCHANGE_KEY", "").strip()
                             else "stackexchange_keep"]
        if sources.se_left is not None and sources.se_left <= keep:
            sources.se_left = None          # unknown again by the time the wait is over
            raise sources.LimitReached(f"done for today, keeping {keep} requests for your own scans",
                                       wait=sources.until_tomorrow())

    def _topics(self, url):
        source = f"forum:{sources.urllib.parse.urlsplit(url).hostname}"

        def step(db, cursor, now):
            page, since = cursor.get("page", 0), sources.day(self._since(now))
            floor, top = cursor.get("floor", since), cursor.get("top", sources.day(now))
            topics = sources.forum_topics(url, page)
            fresh = [t for t in topics if t[2][:10] >= floor]
            todo = [(source, str(i), last, now, {"title": title}) for i, title, last in fresh]
            if topics and len(fresh) * 2 >= len(topics) and page + 1 < self.settings["forum_pages"]:
                return Step({"page": page + 1, "floor": floor, "top": top}, self.settings["forum_gap_seconds"], (), todo)
            return Step({"floor": sources.day(sources.datetime.fromisoformat(top + "T00:00:00+00:00").timestamp() - DAY)},
                        self._poll, (), todo)
        return step

    def _topic(self, url, host):
        source = f"forum:{sources.urllib.parse.urlsplit(url).hostname}"

        def step(db, cursor, now):
            batch = store.waiting_threads(db, source, now, 1)
            if not batch:
                return Step({}, 600)
            _, topic, info = batch[0]
            try:
                posts = sources.forum_topic(url, topic, info["title"], sources.day(self._since(now)))
            except sources.SourceError as e:
                if e.status not in (404, 410):
                    raise
                posts = []                  # deleted or made private since it was listed
            return Step({}, self.settings["forum_gap_seconds"], posts, (), [(source, topic)])
        return step

    def _reddit(self, sub):
        def step(db, cursor, now):
            cursor, wait, posts, (talked,) = _sweep(lambda a, b: sources.reddit_page(sub, a, b),
                                                    cursor, int(now), self._since(now), self._poll)
            todo, settled = [], self.settings["comments_after_days"] * DAY
            for p in posts:
                written = sources.datetime.fromisoformat(p.date + "T00:00:00+00:00").timestamp()
                # The archive counts comments a day or two late, so a zero on a new post means nothing.
                if (analyze.score(p, self.config["rules"])[0] >= self.config["group"]["min_points"]
                        and (talked[p.id] or now - written < settled)):
                    todo.append((p.source, p.id, "1", written + settled, {"title": p.title}))
            return Step(cursor, wait, posts, todo)
        return step

    def _comments(self, sub):
        def step(db, cursor, now):
            batch = store.waiting_threads(db, f"reddit:{sub}", now, 1)
            if not batch:
                return Step({}, 600)
            source, thread, info = batch[0]
            return Step({}, 0, sources.reddit_comments(sub, thread, info["title"]), (), [(source, thread)])
        return step

    # ---- Running ----------------------------------------------------------

    def step(self, db, jobs, now):
        """Do the piece of work that has been due longest. Returns seconds until the next one is due."""
        saved = store.progress(db)

        def due(name):
            return saved[name]["next_run"] if name in saved else 0
        ready = {j.name: max(due(j.name), due(f"service {j.service}")) for j in jobs}
        if not jobs:
            return 600
        # Services still waiting are skipped. Among the others, the job untouched for longest goes first.
        open_jobs = [j for j in jobs if ready[j.name] <= now]
        if not open_jobs:
            return min(ready.values()) - now
        job = min(open_jobs, key=lambda j: due(j.name))
        cursor = saved.get(job.name, {}).get("cursor") or {}
        service = f"service {job.service}"
        try:
            done = job.step(db, cursor, now)
        except (sources.SourceError, KeyError, TypeError, ValueError, AttributeError, OSError) as e:
            self._failed(db, job, cursor, saved, e, now)
            return 0
        store.save_step(db, job.name, done.cursor, now + done.wait, done.posts, done.todo, done.finished)
        # A job with nothing to read asked nobody anything, so it says nothing about the service.
        if done.finished or "answers" not in job.name and "comments" not in job.name and "forum posts" not in job.name:
            store.set_progress(db, service, {"worked": now}, 0)
        return 0

    def _failed(self, db, job, cursor, saved, error, now):
        status, wait = getattr(error, "status", None), getattr(error, "wait", None)
        message = str(error) if isinstance(error, sources.SourceError) else f"unexpected reply ({type(error).__name__})"
        only_this = status is not None and 400 <= status < 500 and status not in (401, 403, 429) \
            or not isinstance(error, (sources.SourceError, OSError))
        name = job.name if only_this and not isinstance(error, sources.LimitReached) else f"service {job.service}"
        before = saved.get(name, {"failures": 0, "cursor": {}})
        failures = before["failures"] + 1
        if wait is None:
            wait = min(900 * 2 ** min(failures - 1, 10), 6 * 3600)
        if name != job.name:                # let another job go first next time, in case this one is the cause
            store.set_progress(db, job.name, cursor, now)
        store.set_progress(db, name, cursor if name == job.name else before["cursor"], now + max(wait, 60),
                           failures, message)

    def run(self):
        """Never let one bad moment (a full disk, a locked file) end the collecting."""
        while not self.stop.is_set():
            try:
                db = self.open_db()
                try:
                    listed, jobs = 0, []
                    while not self.stop.is_set():
                        if time.monotonic() - listed > 600 or not jobs:      # a scan may have added terms
                            jobs, listed = self.jobs(), time.monotonic()
                        wait = self.step(db, jobs, time.time())
                        self.stop.wait(min(max(wait, 0.05), 60))
                finally:
                    db.close()
            except Exception as e:
                print(f"! Collector: {type(e).__name__}: {e}. Trying again in a minute.", flush=True)
                self.stop.wait(60)

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()


def status(db, config, now=None):
    """What each service is doing, for the Library page."""
    now, saved = now or time.time(), store.progress(db)
    jobs = Collector(config).jobs()
    waiting = dict(db.execute("SELECT source, count(*) FROM threads_todo WHERE done = 0 GROUP BY source"))
    found = []
    for service in dict.fromkeys(j.service for j in jobs):
        mine = [j.name for j in jobs if j.service == service]
        own = saved.get(f"service {service}", {"next_run": 0, "failures": 0, "message": "", "cursor": {}})
        lists = [n for n in mine if not any(w in n for w in ("answers", "comments", "forum posts"))]
        # Until its first sweep is over, a job is still reading old posts.
        caught_up = sum("before" not in saved[n]["cursor"] and "page" not in saved[n]["cursor"]
                        and not saved[n]["failures"] for n in lists if n in saved)
        prefix = {"Reddit (Arctic Shift)": "reddit:", "Stack Exchange": "stackexchange:"}.get(
            service, "forum:" + service.removeprefix("Forum ") if service.startswith("Forum ") else "-")
        found.append({"name": service, "problem": own["message"] if own["next_run"] > now else "",
                      "next_try": own["next_run"] if own["next_run"] > now else None,
                      "worked": own["cursor"].get("worked"), "lists": len(lists), "caught_up": caught_up,
                      "threads": sum(n for s, n in waiting.items() if s.startswith(prefix)),
                      "skipped": [f"{n}: {saved[n]['message']}" for n in mine if n in saved and saved[n]["failures"]][:5]})
    return found
