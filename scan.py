"""Runs scans: choose terms, collect posts, group them into problems, save the result."""
import json
import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import analyze
import group
import sources
import store


class ScanError(Exception):
    """A problem to show the user as it is."""


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "field"


# ---- Search terms ---------------------------------------------------------

def _overlap(field, about):
    mine = {s for s, _ in group.words(field)}
    return len(mine & {s for s, _ in group.words(about)})


def _forums_for(field, config):
    ranked = sorted(config.get("forums", []), key=lambda f: -_overlap(field, f["about"]))
    return [f["url"] for f in ranked if _overlap(field, f["about"])]


def _host(url):
    return url.split("//")[-1].strip("/")


def _known(field, config):
    """What config.toml already says about a field: (terms, sites)."""
    near = [i for i in config.get("industries", []) if _overlap(field, i["name"])]
    return ([t for i in near for t in i["terms"]],
            list(dict.fromkeys(i["site"] for i in near)) or config["search"]["default_sites"])


def make_plan(field, config, ai, terms=(), new_terms=False, say=print):
    """Terms, Stack Exchange sites and forums: from the user, the saved file, the AI, or config.toml."""
    file = store.DATA / "terms" / f"{slug(field)}.json"
    listed, sites = _known(field, config)
    forums = _forums_for(field, config)
    if terms:
        return {"groups": [], "terms": list(terms), "sites": sites, "forums": forums}
    if file.exists() and not new_terms:
        try:
            plan = json.loads(file.read_text())
            if not plan["terms"] or not isinstance(plan["sites"], list):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise ScanError(f"{file} is damaged. Fix it, or choose new search terms.") from None
        say(f"Using saved search terms: {file}")
        return {"forums": forums, **plan}
    if ai is None:
        # Without AI, fall back on the field's own words plus work that nearly every business has.
        extra = [f"{field} {w}" for w in ("customers", "pricing", "scheduling", "invoices", "software")]
        return {"groups": [], "terms": listed or [field] + extra,
                "sites": sites, "forums": forums}
    say("Choosing search terms...")
    try:
        choices = sources.stackexchange_sites()
    except sources.SourceError as e:
        say(f"! Stack Exchange site list: {e}")
        choices = {}
    by_host = {_host(f["url"]): f for f in config.get("forums", [])}
    try:
        plan = analyze.suggest(ai, field, {**choices, **{h: f["about"] for h, f in by_host.items()}})
    except analyze.AIError as e:
        raise ScanError(f"The AI step failed: {e}. You can turn AI off and give your own terms.") from e
    plan["forums"] = [by_host[s]["url"] for s in plan["sites"] if s in by_host] or forums
    plan["sites"] = [s for s in plan["sites"] if s not in by_host]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n")
    say(f"Saved to {file} (edit it to steer later runs)")
    return plan


# ---- Collecting -----------------------------------------------------------

class Collector:
    """Reads several sites at once, but each site one request at a time.

    A lane is one site. After a failure the rest of that source is skipped: no knocking on closed doors.
    """

    def __init__(self, config, say):
        self.config, self.say = config, say
        self.found, self.tags, self.warnings, self.failed = {}, defaultdict(set), [], set()
        self.lock = threading.Lock()

    def add(self, posts, tag=""):
        skip = self.config["search"]["skip_titles"]
        with self.lock:
            for p in posts:
                if p.source == "hackernews" and re.search(skip, p.title, re.I):
                    continue
                if p.key in self.found:
                    self.found[p.key].terms |= p.terms
                else:
                    self.found[p.key] = p
                self.tags[p.key].add(tag)

    def _lane(self, jobs):
        started = set()
        for name, tag, action in jobs:
            if name in self.failed:
                continue
            if name not in started:
                started.add(name)
                self.say(f"Reading {name}...")
            try:
                self.add(action(), tag)
            except (sources.SourceError, KeyError, TypeError, ValueError, AttributeError, OSError) as e:
                with self.lock:
                    self.failed.add(name)
                    self.warnings.append(f"{name}: {e}")
                self.say(f"! {name}: {e}")
                if isinstance(e, sources.LimitReached):
                    with self.lock:
                        self.failed |= {other for other, _, _ in jobs}
                    return

    def run(self, lanes):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(self._lane, [jobs for jobs in lanes.values() if jobs]))


def _hn(term, config):
    s = config["search"]
    return lambda: sources.hackernews_search(term, s["max_age_days"], s["results_per_term"])


def _se(term, site, config):
    s = config["search"]
    return lambda: sources.stackexchange_search(term, site, s["stackexchange_max_age_days"], s["results_per_term"])


def _forum(url, terms, limit, config):
    stems = [{s for s, _ in group.words(t)} for t in terms]

    def worth(title):
        have = {s for s, _ in group.words(title)}
        points = sum(r["points"] for r in config["rules"] if re.search(r["pattern"], title, re.I))
        return points + 3 * any(t and t <= have for t in stems) + sum(1 for t in stems if t & have)
    return lambda: sources.discourse(url, config["search"]["stackexchange_max_age_days"], limit, worth)


def collect(field, plan, config, say, feeds=(), imports=()):
    cfg, c, lanes = config["search"], Collector(config, say), defaultdict(list)
    for term in plan["terms"]:
        lanes["hn"].append(("Hacker News", "", _hn(term, config)))
    for site in plan["sites"][:cfg["max_stackexchange_sites"]]:
        for term in plan["terms"]:
            lanes["se"].append((f"Stack Exchange ({site})", "", _se(term, site, config)))
    for url in plan.get("forums", [])[:cfg["max_forums"]]:
        lanes[url].append((f"Forum {_host(url)}", "", _forum(url, plan["terms"], cfg["topics_per_forum"], config)))
    urls = list(config["feeds"].get("all", [])) + list(feeds)
    for name, listed in config["feeds"].items():
        if name != "all" and slug(name) == slug(field):
            urls += listed
    for url in dict.fromkeys(urls):
        lanes[url].append((f"Feed {url}", "", lambda url=url: sources.rss(url)))
    for path in imports:
        lanes["import"].append((f"Import {path}", "", lambda path=path: sources.import_files(path)))
    c.run(lanes)

    # Open the best threads in full. Search engines also return posts with the words scattered about: skip those.
    group.mark_terms(c.found.values(), plan["terms"])
    searchable = [p for p in c.found.values() if p.terms and p.source.startswith(("hackernews", "stackexchange"))]
    threads = analyze.rank_threads(searchable, config["rules"])[:cfg["threads_to_read"]]
    if threads:
        say(f"Reading the {len(threads)} best threads in full...")
    lanes = defaultdict(list)
    for source, thread in threads:
        if source == "hackernews":
            lanes["hn"].append(("Hacker News", "", lambda t=thread: sources.hackernews_thread(t)))
            continue
        site = source.split(":")[1]
        question = next(p for p in searchable if (p.source, p.thread) == (source, thread))
        lanes["se"].append((f"Stack Exchange ({site})", "",
                            lambda s=site, q=question: sources.stackexchange_thread(s, q)))
    c.run(lanes)
    return list(c.found.values()), c.warnings


def from_library(db, name, terms, config, strict=False):
    """Posts the collector saved earlier that mention the terms.

    Forums and subreddits belong to a field, so only fitting ones are used. When none fits, a deep scan
    looks in all of them; a comparison of industries (strict) looks in none."""
    cfg = config["search"]
    places = [(f"forum:{_host(f['url'])}", f["about"]) for f in config.get("forums", [])]
    places += [(f"reddit:{s['name']}", s["about"]) for s in config.get("subreddits", [])]
    fitting = {source for source, about in places if _overlap(name, about)}
    now = time.time()
    recent = sources.day(now - cfg["max_age_days"] * 86400)
    found = []
    for p in store.search_posts(db, terms, sources.day(now - cfg["stackexchange_max_age_days"] * 86400),
                                cfg["library_posts"]):
        if p.source.startswith(("forum:", "reddit:")) and p.source not in fitting and (fitting or strict):
            continue
        if p.source == "hackernews" and (p.date < recent or re.search(cfg["skip_titles"], p.title, re.I)):
            continue
        found.append(p)
    return found


# ---- Numbers for the charts -----------------------------------------------

def measure(leads, posts, rules):
    """Add what the charts need to each problem, counted from the posts behind it."""
    by_key = {p.key: p for p in posts}
    by_url = {p.url: p.key for p in posts if p.url.startswith("http")}
    for lead in leads:
        keys = [tuple(k) for k in lead.pop("posts", [])] or [
            by_url[e["url"]] for e in lead["evidence"] if e["kind"] != "against" and e["url"] in by_url]
        mine = [by_key[k] for k in dict.fromkeys(keys)]
        scored = [analyze.score(p, rules) for p in mine]
        lead["numbers"] = {
            "posts": len(mine),
            "severity": round(sum(s for s, _ in scored) / len(scored), 1) if scored else 0,
            "money": sum("lost money" in names for _, names in scored),
            "time": sum("lost time" in names for _, names in scored),
            "workarounds": sum("workaround" in names for _, names in scored),
            "months": dict(sorted(Counter(p.date[:7] for p in mine if p.date).items())),
            "sources": dict(Counter(p.source for p in mine).most_common())}
    return leads


def summarize(posts, config):
    """Totals for one field or industry."""
    least = config["group"]["min_points"]
    scored = [(p, *analyze.score(p, config["rules"])) for p in posts]
    bad = [(p, names) for p, points, names in scored if points >= least]
    return {"posts": len(posts), "complaints": len(bad), "people": len({p.person for p, _ in bad}),
            "money": sum("lost money" in n for _, n in bad), "time": sum("lost time" in n for _, n in bad),
            "months": dict(sorted(Counter(p.date[:7] for p, _ in bad if p.date).items())),
            "sources": {s: [n, sum(p.source == s for p, _ in bad)]
                        for s, n in Counter(p.source for p in posts).most_common()}}


# ---- Scans ----------------------------------------------------------------

def deep(field, config, ai=None, terms=(), new_terms=False, feeds=(), imports=(), db=None, say=print):
    """Scan one field. Returns everything a report or page needs, after saving it."""
    plan = make_plan(field, config, ai, terms, new_terms, say)
    if plan["groups"]:
        say("Groups: " + "; ".join(plan["groups"]))
    say("Terms: " + ", ".join(plan["terms"]))
    posts, warnings = collect(field, plan, config, say, feeds, imports)
    db = db or store.open_db()
    have = {p.key for p in posts}
    saved = [p for p in from_library(db, field, plan["terms"], config) if p.key not in have]
    say(f"Found {len(saved)} more posts in the library.")
    new = store.save_posts(db, posts)
    posts += saved
    if not posts:
        raise ScanError("Nothing was collected. " + ("; ".join(warnings) or "Try other search terms."))
    say(f"Using {len(posts)} posts, {new} of them new.")
    say("Grouping complaints...")
    grouped = measure(group.problems(posts, config["rules"], plan["terms"], config["group"]), posts, config["rules"])
    leads, removed = None, 0
    if ai:
        chosen = analyze.choose_posts(posts, config["rules"], config["ai"])
        say(f"AI is reading the {len(chosen)} most relevant posts (this can take a few minutes)...")
        try:
            leads, removed = analyze.find_leads(ai, field, chosen, store.earlier_leads(db, slug(field)), config["ai"])
            store.save_leads(db, slug(field), leads)
            measure(leads, posts, config["rules"])
        except analyze.AIError as e:
            warnings.append(f"AI analysis failed, so only the rule-based results are shown: {e}")
            say("! " + warnings[-1])
    data = {"totals": summarize(posts, config), "warnings": warnings, "terms": plan["terms"], "removed": removed,
            "used_ai": leads is not None}
    number = store.save_scan(db, "deep", field, data,
                             [("ai", "", l) for l in leads or []] + [("rules", "", l) for l in grouped])
    return {"id": number, "plan": plan, "posts": posts, "warnings": warnings, "leads": leads,
            "removed": removed, "grouped": grouped}


def broad(config, db=None, say=print):
    """Compare all industries in config.toml with a few searches each. No AI."""
    cfg, c, lanes = config["search"], Collector(config, say), defaultdict(list)
    for i in config["industries"]:
        for n, term in enumerate(i["terms"][:cfg["broad_terms"]]):
            lanes["hn"].append(("Hacker News", i["name"], _hn(term, config)))
            if n < 2:
                lanes["se"].append((f"Stack Exchange ({i['site']})", i["name"], _se(term, i["site"], config)))
        for url in _forums_for(i["name"], config)[:1]:
            lanes[url].append((f"Forum {_host(url)}", i["name"],
                               _forum(url, i["terms"], cfg["topics_per_forum"] // 2, config)))
    c.run(lanes)
    db = db or store.open_db()
    new, live = store.save_posts(db, list(c.found.values())), len(c.found)
    for i in config["industries"]:
        c.add(from_library(db, i["name"], i["terms"], config, strict=True), i["name"])
    if not c.found:
        raise ScanError("Nothing was collected. " + "; ".join(c.warnings))
    say(f"Using {len(c.found)} posts: {live} read now ({new} of them new) and the rest from the library.")
    say("Grouping complaints...")
    industries, found = [], []
    limits = {**config["group"], "max_posts": config["group"]["max_posts_broad"]}
    for i in config["industries"]:
        posts = [p for k, p in c.found.items() if i["name"] in c.tags[k]]
        leads = group.problems(posts, config["rules"], i["terms"], limits)[:5] if posts else []
        found += [("rules", i["name"], l) for l in measure(leads, posts, config["rules"])]
        industries.append({"name": i["name"], **summarize(posts, config)})
    return {"id": store.save_scan(db, "broad", "All industries",
                                  {"industries": industries, "warnings": c.warnings}, found)}


def adopt_earlier(db, config):
    """Show command-line results from before the website as scans, once."""
    if db.execute("SELECT 1 FROM scans").fetchone() or not db.execute("SELECT 1 FROM leads").fetchone():
        return
    posts, fields = store.all_posts(db), [f for f, in db.execute("SELECT DISTINCT field FROM leads")]
    for field in fields:
        latest = {root: json.loads(d) for root, d in db.execute(
            "SELECT root, data FROM leads WHERE field = ? ORDER BY number", (field,))}
        file = store.DATA / "terms" / f"{field}.json"
        try:
            terms = json.loads(file.read_text())["terms"]
        except (OSError, ValueError, KeyError):
            terms = []
        # Old posts were not saved per field, so rule-based groups are only fair when there was one field.
        grouped = group.problems(posts, config["rules"], terms, config["group"]) if len(fields) == 1 else []
        data = {"totals": summarize(posts if grouped else [], config), "terms": terms, "removed": 0,
                "used_ai": True, "warnings": ["Built from earlier command-line runs."]}
        store.save_scan(db, "deep", field, data,
                        [("ai", "", l) for l in measure(list(latest.values()), posts, config["rules"])]
                        + [("rules", "", l) for l in measure(grouped, posts, config["rules"])])
