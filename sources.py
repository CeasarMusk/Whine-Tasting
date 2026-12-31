"""Where posts come from. Each source is one function that returns a list of Post."""
import csv
import gzip
import hashlib
import html
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

HN = "https://hn.algolia.com/api/v1"
SE = "https://api.stackexchange.com/2.3"
ARCTIC = "https://arctic-shift.photon-reddit.com/api"
MAX_BYTES = 20_000_000


class SourceError(Exception):
    """status is the HTTP code, if there was one; wait is how many seconds the site asked us to stay away."""

    def __init__(self, message, status=None, wait=None):
        super().__init__(message)
        self.status, self.wait = status, wait


class LimitReached(SourceError):
    """The whole service said to stop for now, not just one of its sites."""


@dataclass
class Post:
    source: str      # "hackernews", "stackexchange:diy", "forum:host", "reddit:Plumbing", ...
    id: str          # unique within the source
    thread: str      # posts in one discussion share this
    author: str
    date: str        # YYYY-MM-DD, or "" when unknown
    url: str
    title: str
    text: str
    terms: set = field(default_factory=set)

    @property
    def key(self):
        return (self.source, self.id)

    @property
    def person(self):
        # A Reddit name is the same person in every subreddit.
        return f"{'reddit' if self.source.startswith('reddit:') else self.source}/{self.author}"


class _Text(HTMLParser):
    BLOCKS = {"p", "br", "div", "li", "tr", "pre", "blockquote", "h1", "h2", "h3", "h4"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def tidy(text):
    """Drop control characters and collapse runs of spaces and blank lines."""
    text = "".join(c for c in text if c == "\n" or c.isprintable() or c.isspace())
    text = re.sub(r"[^\S\n]+", " ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()


def strip_html(markup):
    parser = _Text()
    parser.feed(markup or "")
    parser.close()
    return tidy("".join(parser.out))


_next, _pace_lock = {}, threading.Lock()


def pace(service, gap):
    """Wait for this service's next turn. The collector and scans share the turns, so together they
    never ask more often than once every gap seconds."""
    with _pace_lock:
        start = max(time.monotonic(), _next.get(service, 0.0))
        _next[service] = start + gap
    time.sleep(max(0.0, start - time.monotonic()))


def _hold(service, seconds):
    with _pace_lock:
        _next[service] = max(_next.get(service, 0.0), time.monotonic() + seconds)


def _wait(headers):
    for name in ("Retry-After", "X-RateLimit-Reset"):
        try:
            return min(86400.0, max(0.0, float(headers.get(name))))
        except (TypeError, ValueError):
            pass
    return None


def _read(request):
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read(MAX_BYTES + 1)
        if response.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return body


def fetch(url):
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise SourceError(f"not a web address: {url}")
    request = urllib.request.Request(
        url, headers={"User-Agent": "whine-tasting/1.0", "Accept-Encoding": "gzip"})
    try:
        try:
            body = _read(request)
        except (OSError, EOFError) as e:
            # Try once more after a brief network or server fault, never after a refusal (4xx).
            if isinstance(e, urllib.error.HTTPError) and e.code < 500:
                raise
            time.sleep(2)
            body = _read(request)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            raw = e.read()
            if e.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            reply = json.loads(raw)
            detail = str(reply.get("error_message") or reply.get("error") or "")[:200]
        except Exception:
            pass
        raise SourceError(f"HTTP {e.code} {detail}".strip(), e.code, _wait(e.headers or {})) from e
    except (OSError, EOFError) as e:
        raise SourceError(str(e)) from e
    if len(body) > MAX_BYTES:
        raise SourceError("response too large")
    return body


def fetch_json(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        return json.loads(fetch(url))
    except ValueError as e:
        raise SourceError("unreadable reply") from e


def day(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d") if timestamp else ""


# ---- Hacker News ----------------------------------------------------------

def _hackernews(path, params=None):
    pace("hackernews", 0.4)            # their limit is 10,000 requests an hour
    return fetch_json(f"{HN}/{path}", params)


def _hn_posts(hits, term):
    posts = []
    for h in hits:
        text = strip_html(h.get("comment_text") or h.get("story_text"))
        if text:
            posts.append(Post("hackernews", h["objectID"], str(h.get("story_id") or h["objectID"]),
                              h.get("author") or "unknown", day(h.get("created_at_i")),
                              f"https://news.ycombinator.com/item?id={h['objectID']}",
                              strip_html(h.get("story_title") or h.get("title")), text, {term}))
    return posts


def hackernews_search(term, max_age_days, limit):
    since = int(time.time()) - max_age_days * 86400
    params = {"query": f'"{term}"', "tags": "(comment,ask_hn)", "advancedSyntax": "true",
              "hitsPerPage": limit, "numericFilters": f"created_at_i>{since}"}
    hits = _hackernews("search", params)["hits"]
    if len(hits) < 3 and " " in term:      # exact phrase too rare: match all the words instead
        seen = {h["objectID"] for h in hits}
        params["query"] = term
        hits += [h for h in _hackernews("search", params)["hits"] if h["objectID"] not in seen]
    return _hn_posts(hits, term)


def hackernews_page(term, since, before, size=200):
    """Posts written from since up to before, newest first: (posts, their times, whether there are more).

    Moving "before" back is how to get past the 1,000 results one search can return."""
    hits = _hackernews("search_by_date", {
        "query": f'"{term}"', "tags": "(comment,ask_hn)", "advancedSyntax": "true", "hitsPerPage": size,
        "numericFilters": f"created_at_i>={int(since)},created_at_i<{int(before)}"})["hits"]
    return _hn_posts(hits, term), [h["created_at_i"] for h in hits], len(hits) >= size


def hackernews_thread(story_id):
    story = _hackernews(f"items/{story_id}")
    title, posts, stack = strip_html(story.get("title")), [], [story]
    while stack:
        item = stack.pop()
        stack.extend(item.get("children") or [])
        text = strip_html(item.get("text"))
        if text:
            posts.append(Post("hackernews", str(item["id"]), str(story_id),
                              item.get("author") or "unknown", day(item.get("created_at_i")),
                              f"https://news.ycombinator.com/item?id={item['id']}", title, text))
    return posts


# ---- Stack Exchange -------------------------------------------------------

se_left = None       # requests left today, as last reported by Stack Exchange


def until_tomorrow():
    """Seconds until ten past midnight UTC, when daily limits have started again."""
    return 86400 - time.time() % 86400 + 600


def _stackexchange(path, **params):
    global se_left
    if key := os.environ.get("STACKEXCHANGE_KEY", "").strip():
        params["key"] = key
    pace("stackexchange", 0.1)
    try:
        data = fetch_json(f"{SE}/{path}", params)
    except SourceError as e:
        if "too many requests" in str(e) or e.status == 429 or str(e).startswith("HTTP 429"):
            m = re.search(r"available in (\d+) seconds", str(e))
            raise LimitReached("the free daily limit is used up; try again tomorrow", e.status,
                               int(m[1]) if m else e.wait or until_tomorrow()) from e
        raise
    _hold("stackexchange", data.get("backoff", 0))
    se_left = data.get("quota_remaining", se_left)
    return data


def stackexchange_sites():
    """Main sites as {short name: description}."""
    sites, page, more = {}, 1, True
    while more and page <= 5:
        data = _stackexchange("sites", pagesize=200, page=page)
        for s in data["items"]:
            if s.get("site_type") == "main_site":
                sites[s["api_site_parameter"]] = strip_html(f"{s['name']}: {s.get('audience', '')}")
        more, page = data.get("has_more"), page + 1
    return sites


def _se_post(site, item, question_id, title, url):
    return Post(f"stackexchange:{site}", str(item.get("answer_id") or item["question_id"]),
                str(question_id), strip_html(item.get("owner", {}).get("display_name")) or "unknown",
                day(item.get("creation_date")), url, title, strip_html(item.get("body")))


def stackexchange_search(term, site, max_age_days, limit):
    data = _stackexchange("search/advanced", q=term, site=site, sort="relevance", order="desc",
                          pagesize=limit, filter="withbody",
                          fromdate=int(time.time()) - max_age_days * 86400)
    posts = []
    for item in data["items"]:
        post = _se_post(site, item, item["question_id"], strip_html(item["title"]), item["link"])
        post.terms.add(term)
        posts.append(post)
    return posts


def stackexchange_thread(site, question):
    """Answers to a question we already have."""
    data = _stackexchange(f"questions/{question.thread}/answers", site=site, sort="votes",
                          order="desc", pagesize=30, filter="withbody")
    base = question.url.split("/questions/")[0]
    return [_se_post(site, a, question.thread, question.title, f"{base}/a/{a['answer_id']}")
            for a in data["items"]]


def stackexchange_page(term, site, since, before, size=100):
    """Questions asked from since up to before, newest first: (posts, times, more, questions with answers)."""
    data = _stackexchange("search/advanced", q=term, site=site, sort="creation", order="desc", pagesize=size,
                          filter="withbody", fromdate=int(since), todate=int(before))
    posts, answered = [], []
    for item in data["items"]:
        title = strip_html(item["title"])
        posts.append(_se_post(site, item, item["question_id"], title, item["link"]))
        if item.get("answer_count"):
            answered.append((str(item["question_id"]), str(item["answer_count"]), {"title": title, "url": item["link"]}))
    return posts, [i["creation_date"] for i in data["items"]], bool(data.get("has_more")), answered


def stackexchange_answers(site, questions):
    """Answers to many questions at once. questions: {id: {"title", "url"}}, at most 100."""
    posts, page, more = [], 1, True
    while more and page <= 5:
        data = _stackexchange(f"questions/{';'.join(questions)}/answers", site=site, sort="votes", order="desc",
                              pagesize=100, page=page, filter="withbody")
        for a in data["items"]:
            q = questions[str(a["question_id"])]
            posts.append(_se_post(site, a, a["question_id"], q["title"],
                                  f"{q['url'].split('/questions/')[0]}/a/{a['answer_id']}"))
        more, page = data.get("has_more"), page + 1
    return posts


# ---- Reddit, through the Arctic Shift archive -----------------------------
# A free archive run by volunteers. Reddit itself is never contacted.

GONE = ("", "[deleted]", "[removed]", "[removed by reddit]")


def _arctic(path, **params):
    pace("arctic", 2.0)
    data = fetch_json(f"{ARCTIC}/{path}", params)
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise SourceError(f"unexpected reply: {str(data.get('error') if isinstance(data, dict) else data)[:200]}")
    return data["data"]


def _reddit_post(sub, item, thread, title, text, path):
    author = item.get("author") or "[deleted]"
    text = tidy(html.unescape(text or ""))
    if text.lower() in GONE or author.lower() in ("[deleted]", "automoderator"):
        return None
    return Post(f"reddit:{sub}", str(item["id"]), thread, author, day(int(item["created_utc"])),
                f"https://www.reddit.com/comments/{path}", title, text)


def reddit_page(sub, since, before, size=100):
    """Posts from since up to before, newest first: (posts, times, more, {post id: number of comments}).

    The archive notes scores and comment counts about 36 hours after a post was written."""
    items = _arctic("posts/search", subreddit=sub, after=int(since), before=int(before), sort="desc", limit=size)
    posts, talked = [], {}
    for item in items:
        title = tidy(html.unescape(item.get("title") or ""))
        post = _reddit_post(sub, item, str(item["id"]), title, item.get("selftext"), f"{item['id']}/")
        if post:
            posts.append(post)
            talked[post.id] = item.get("num_comments") or 0
    return posts, [int(i["created_utc"]) for i in items], len(items) >= size, talked


def reddit_comments(sub, post_id, title):
    posts, stack = [], [_arctic("comments/tree", link_id=f"t3_{post_id}", limit=500)]
    while stack:                       # replies nest, and a comment without any has "" instead of a list
        item = stack.pop()
        if isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            if item.get("kind") == "more":
                continue
            inner = item["data"] if isinstance(item.get("data"), dict) else item
            stack += [inner.get("children"), inner.get("replies")]
            if "body" in inner:
                post = _reddit_post(sub, inner, post_id, title, inner["body"], f"{post_id}/_/{inner['id']}/")
                if post:
                    posts.append(post)
    return posts


# ---- Forums running Discourse --------------------------------------------

def _allowed(base):
    """Return a function that says whether robots.txt permits a path."""
    rules = urllib.robotparser.RobotFileParser()
    try:
        rules.parse(fetch(f"{base}/robots.txt").decode("utf-8", "replace").splitlines())
    except SourceError as e:
        if not str(e).startswith(("HTTP 404", "HTTP 410")):
            raise
        rules.parse([])
    return lambda path: rules.can_fetch("whine-tasting/1.0", base + path)


_robots = {}


def _forum(base):
    """(address, host, a function that reads one page as JSON). robots.txt is read again every hour."""
    base = base.rstrip("/")
    host = urllib.parse.urlsplit(base).hostname
    read_at, allowed = _robots.get(base, (None, None))
    if read_at is None or time.monotonic() - read_at > 3600:
        pace(host, 1.0)
        allowed = _allowed(base)
        _robots[base] = (time.monotonic(), allowed)

    def get(path):
        if not allowed(path):
            raise SourceError(f"{host} does not allow automated reading")
        pace(host, 1.0)
        return fetch_json(base + path)
    return base, host, get


def _topic_posts(base, host, topic_id, data, title, since):
    posts = []
    for p in data["post_stream"]["posts"]:
        text = strip_html(p.get("cooked"))
        if text and p.get("post_type", 1) == 1 and p["created_at"][:10] >= since:
            posts.append(Post(f"forum:{host}", str(p["id"]), str(topic_id), p["username"],
                              p["created_at"][:10], f"{base}/t/{topic_id}/{p['post_number']}",
                              strip_html(title), text))
    return posts


def discourse(base, max_age_days, limit, worth):
    """Read the most promising discussions. worth(title) scores a topic by its title.

    Forums ask robots not to use their search page, so this reads the topic lists and picks from them.
    """
    base, host, get = _forum(base)
    since, topics = day(time.time() - max_age_days * 86400), {}
    for path in ("/top.json?period=yearly", "/top.json?period=yearly&page=1",
                 "/top.json?period=all", "/latest.json"):
        for t in get(path)["topic_list"]["topics"]:
            if not t.get("pinned") and (t.get("last_posted_at") or "")[:10] >= since:
                topics[t["id"]] = t
    best = sorted(topics.values(), key=lambda t: (worth(t["title"]), min(t["posts_count"], 20), t["id"]),
                  reverse=True)
    posts = []
    for t in best[:limit]:
        posts += _topic_posts(base, host, int(t["id"]), get(f"/t/{int(t['id'])}.json"), t["title"], since)
    return posts


def forum_topics(base, page):
    """One page of the newest discussions: [(id, title, last posted at)]. An empty list is the end."""
    _, _, get = _forum(base)
    return [(int(t["id"]), t["title"], t.get("last_posted_at") or "")
            for t in get(f"/latest.json?page={int(page)}")["topic_list"]["topics"] if not t.get("pinned")]


def forum_topic(base, topic_id, title, since):
    base, host, get = _forum(base)
    return _topic_posts(base, host, int(topic_id), get(f"/t/{int(topic_id)}.json"), title, since)


# ---- RSS and Atom ---------------------------------------------------------

def parse_feed(body, url):
    if b"<!ENTITY" in body:
        raise SourceError("feed uses unsafe XML")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise SourceError("not a valid RSS or Atom feed") from e
    host = urllib.parse.urlsplit(url).hostname or "feed"
    posts = []
    for item in root.iter():
        if item.tag.split("}")[-1] not in ("item", "entry"):
            continue
        found = {}
        for child in item:
            name = child.tag.split("}")[-1]
            value = "".join(child.itertext()).strip()
            if name == "link":
                if child.get("rel", "alternate") != "alternate":
                    continue
                value = value or child.get("href", "")
            if name == "author":           # Atom nests the name
                value = next((e.text or "" for e in child if e.tag.split("}")[-1] == "name"), value)
            if value:
                found.setdefault(name, value)
        text = strip_html(max((found.get(n, "") for n in ("encoded", "content", "description", "summary")),
                              key=len))
        title = strip_html(found.get("title"))
        link = urllib.parse.urljoin(url, found.get("link", ""))
        if urllib.parse.urlsplit(link).scheme not in ("http", "https"):
            link = url
        if not (text or title):
            continue
        when = found.get("pubDate") or found.get("published") or found.get("updated") or found.get("date") or ""
        try:
            date = parsedate_to_datetime(when).strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            date = when[:10] if re.match(r"\d{4}-\d\d-\d\d", when) else ""
        posts.append(Post(f"rss:{host}", found.get("guid") or found.get("id") or link, link,
                          strip_html(found.get("creator") or found.get("author")) or "unknown",
                          date, link, title, text or title))
    return posts


def rss(url):
    return parse_feed(fetch(url), url)


# ---- Files saved by hand --------------------------------------------------

def import_files(path):
    """Read .txt, .md, .html and .csv files. A line of --- separates posts by different people.

    Optional first lines in each post: "author: name", "date: 2026-01-31", "url: https://...".
    """
    path = Path(path).expanduser()
    if not path.exists():
        raise SourceError(f"no such file or folder: {path}")
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    posts = []
    for file in files:
        kind = file.suffix.lower()
        if kind == ".csv":
            posts += _csv_rows(file)
            continue
        if kind not in (".txt", ".md", ".html", ".htm"):
            continue
        raw = file.read_text(encoding="utf-8", errors="replace")
        text = strip_html(raw) if kind.startswith(".htm") else tidy(raw)
        for number, section in enumerate(re.split(r"(?m)^-{3,}$", text), 1):
            info, body = {}, section.strip()
            while m := re.match(r"(?i)(author|date|url):[ ]*(.*)(?:\n|$)", body):
                info[m[1].lower()] = m[2].strip()
                body = body[m.end():]
            url = info.get("url", "")
            if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
                url = file.resolve().as_uri()
            author = info.get("author") or f"{file.name} section {number}"
            for piece in _pieces(body):
                digest = hashlib.sha256(f"{author}\n{piece}".encode()).hexdigest()[:16]
                posts.append(Post("import", digest, str(file.resolve()), author,
                                  info.get("date", ""), url, file.stem, piece))
    return posts


def _csv_rows(file):
    """One post per row, from the column holding the longest text. Knows the US CFPB complaint export."""
    rows = list(csv.DictReader(io.StringIO(file.read_text(encoding="utf-8-sig", errors="replace"))))
    rows = [{(k or "").strip().lower(): v for k, v in r.items() if isinstance(v, str)} for r in rows]
    if not rows:
        return []
    column = max(rows[0], key=lambda k: sum(len(r.get(k, "")) for r in rows[:200]))
    posts = []
    for number, r in enumerate(rows, 2):
        text = tidy(strip_html(r.get(column, "")))
        if len(text) < 20:
            continue
        when = r.get("date") or r.get("date received") or ""
        if m := re.fullmatch(r"(\d\d)/(\d\d)/(\d{2,4})", when):
            when = f"{m[3] if len(m[3]) == 4 else '20' + m[3]}-{m[1]}-{m[2]}"
        author = r.get("author") or f"{file.name} row {number}"
        url = r.get("url", "")
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            url = file.resolve().as_uri()
        title = r.get("title") or r.get("issue") or file.stem
        for piece in _pieces(text):
            digest = hashlib.sha256(f"{author}\n{piece}".encode()).hexdigest()[:16]
            posts.append(Post("import", digest, str(file.resolve()), author,
                              when if re.match(r"\d{4}-\d\d-\d\d", when) else "", url, title, piece))
    return posts


def _pieces(text, size=1300):
    """Split long text at line breaks (or mid-line if it must) so none of it is cut later."""
    piece = ""
    for line in text.split("\n"):
        for part in (line[i:i + size] for i in range(0, max(1, len(line)), size)):
            if piece and len(piece) + len(part) > size:
                yield piece
                piece = ""
            piece = f"{piece}\n{part}" if piece else part
    if piece.strip():
        yield piece
