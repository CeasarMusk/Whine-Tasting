#!/usr/bin/env python3
"""Whine Tasting: find work problems that people describe online. See README.md."""
import argparse
import json
import re
import sys
import tomllib
from collections import defaultdict
from datetime import date

import analyze
import scan
import store
from scan import slug
from store import earlier_leads, open_db, save_leads, save_posts  # noqa: F401 (used by tests)

# ---- Report ---------------------------------------------------------------

def md(text):
    """Make outside text safe to place on one line of Markdown."""
    text = re.sub(r"\s+", " ", str(text)).strip()
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", text)


def link(url):
    return "<" + re.sub(r"[<>\s]", "", url) + ">"


KINDS = [("pain", "What people say"), ("cost", "Money, time or customers lost"),
         ("workaround", "What they do today"), ("against", "Evidence against")]


def report(field, plan, posts, warnings, leads, removed, ranked):
    out = [f"# Problems in: {md(field)}", "",
           f"{date.today().isoformat()} · {len(posts)} posts collected", ""]
    out += [f"> **Warning:** {md(w)}" for w in warnings] + [""] * bool(warnings)
    if leads is not None:
        if not any(l["rating"] != "weak" for l in leads):
            out += ["**No strong lead this time.** "
                    + ("The ones below are weak: treat them as hints. " if leads else "")
                    + "Try a narrower field, --new-terms, or import posts from forums this group uses.", ""]
        for n, lead in enumerate(leads, 1):
            again = " · seen in an earlier run" if lead["same_as"] else ""
            out += [f"## {n}. {md(lead['problem'])}", "",
                    f"**Evidence: {lead['rating']}** · {lead['people']} different people{again}  ",
                    f"**Who has it:** {md(lead['who'])}", "", md(lead["summary"]), ""]
            for kind, heading in KINDS:
                quotes = [e for e in lead["evidence"] if e["kind"] == kind]
                if quotes:
                    out += [f"**{heading}**", ""]
                    out += [f"- \"{md(e['quote'])}\" — {md(e['author'])}, {md(e['date'] or 'date unknown')}"
                            f"{' (**promoting something; not counted**)' if e['promo'] else ''} {link(e['url'])}"
                            for e in quotes] + [""]
            out += ["**Why it could fail** (AI opinion)", ""]
            out += [f"- {md(r)}" for r in lead["reasons_it_could_fail"]]
            out += ["", f"**Cheapest first test** (AI opinion): {md(lead['first_test'])}", ""]
        out += ["---", "", "Every quote was checked word for word against the saved post. Summaries are "
                f"AI-written. Quotes removed because they did not match: {removed}.", "",
                "This shows that people complain, not that they will pay. Ask them.", ""]
    else:
        out += ["## Posts ranked by the rules in config.toml", ""]
        for p, points, why in ranked:
            out += [f"- **{points}** ({', '.join(why) or 'search match'}) {md(p.title)}: "
                    f"\"{md(p.text[:300])}\" — {md(p.author)}, {md(p.date or 'date unknown')} {link(p.url)}"]
        out.append("")
    out += ["## Searched for", "", md(", ".join(plan["terms"])), ""]
    if plan["sites"]:
        out += ["Stack Exchange sites: " + md(", ".join(plan["sites"])), ""]
    return "\n".join(out)


# ---- Commands -------------------------------------------------------------

def say(message):
    print(f"  {message}" if message.startswith("!") else message,
          file=sys.stderr if message.startswith("!") else sys.stdout)


def find(args):
    ai = None if args.no_ai else analyze.AI(args.config["ai"])
    terms = [t.strip() for t in (args.terms or "").split(",") if t.strip()]
    if args.terms is not None and not terms:
        sys.exit("--terms was empty.")
    try:
        done = scan.deep(args.field, args.config, ai, terms, args.new_terms, args.feed, args.imports,
                         open_db(args.db), say)
    except scan.ScanError as e:
        sys.exit(str(e))
    posts, leads, rules = done["posts"], done["leads"], args.config["rules"]
    scored = [(p, *analyze.score(p, rules)) for p in posts]
    ranked = sorted(scored, key=lambda s: (s[1], bool(s[0].terms), s[0].date), reverse=True)[:40]

    folder = store.DATA / "reports"
    folder.mkdir(exist_ok=True)
    file = folder / f"{slug(args.field)}-{date.today().isoformat()}.md"
    number = 2
    while file.exists():
        file = folder / f"{slug(args.field)}-{date.today().isoformat()}-{number}.md"
        number += 1
    file.write_text(report(args.field, done["plan"], posts, done["warnings"], leads, done["removed"], ranked))
    print()
    for n, lead in enumerate(done["grouped"] if leads is None else leads, 1):
        print(f"{n}. [{lead['rating']}, {lead['people']} people] {lead['problem']}")
    if leads == []:
        print("No supported leads this time.")
    print(f"\nReport: {file}\nCharts: start the website and open this scan.")


def serve(args):
    import web
    web.serve(args.config, args.port)


def history(args):
    groups = defaultdict(list)
    for root, field, day, problem, rating, data in open_db(args.db).execute(
            "SELECT root, field, day, problem, rating, data FROM leads ORDER BY number"):
        groups[root].append((field, day, problem, rating, json.loads(data)))
    if not groups:
        print("No leads yet. Run: uv run whine.py find \"your field\"")
        return
    rows = []
    for runs in groups.values():
        people = {e["person"] for r in runs for e in r[4]["evidence"]
                  if e["kind"] != "against" and not e["promo"]}
        rows.append((len(people), len(runs), runs))
    for people, times, runs in sorted(rows, key=lambda r: r[:2], reverse=True):
        field, day, problem, rating, _ = runs[-1]
        print(f"[{field}] {problem}\n    {people} different people · found in {times} run(s) · "
              f"{runs[0][1]} to {day} · latest rating: {rating}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Find work problems people describe online.")
    parser.add_argument("--db", default=None, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    f = commands.add_parser("find", help="search a field and write a report")
    f.add_argument("field", help='for example "tech" or "plumbing"')
    f.add_argument("--import", dest="imports", action="append", default=[], metavar="PATH",
                   help="file or folder of saved .txt, .md or .html (repeatable)")
    f.add_argument("--feed", action="append", default=[], metavar="URL", help="RSS feed (repeatable)")
    f.add_argument("--terms", help="your own search terms, separated by commas")
    f.add_argument("--new-terms", action="store_true", help="ignore saved terms and ask the AI again")
    f.add_argument("--no-ai", action="store_true", help="group and rank with rules only")
    f.set_defaults(run=find)
    commands.add_parser("history", help="show leads across all runs").set_defaults(run=history)
    w = commands.add_parser("serve", help="open the website on this computer")
    w.add_argument("--port", type=int, default=8321)
    w.set_defaults(run=serve)
    args = parser.parse_args(argv)
    args.config = tomllib.loads((store.HOME / "config.toml").read_text())
    store.prepare()
    args.run(args)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
