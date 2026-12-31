"""Group complaints into problems with plain rules: no AI, no network."""
import math
import re
from collections import Counter, defaultdict

import analyze

STOP = set("""aren couldn shouldn wouldn weren hadn mustn ain fuck fucking shit a about after again all also always am an and any anyone anything are around as at back
be because been before being better both but by came can cannot com come could day did didn do does
doesn doing don done down each either else enough even ever every everyone everything far few find
first for from get gets getting give go goes going gone good got great had has hasn have haven having
he her here hey hi him his how however http https i if in instead into is isn it its itself just keep
kind know last least less let like likely little ll long look looking lot lots made make makes making
many may maybe me mean might more most much must my need needs never new next nice no non nor not
nothing now of off often ok old on once one only or other others our out over own part people per
please point post pretty probably put quite rather re read really right said same say says see seem
seems she should show since so some someone something sometimes still such sure take than thank thanks
that the their them then there these they thing things think this those though through time to too
tried try trying two under until up us use used useful user users uses using usually ve very want
wanted was wasn way we well went were what when where whether which while who whole why will with
within without won work working works would www yeah year years yes yet you your""".split())
PROMO = re.compile(r"""\b(i|we)(\s+(just|recently|actually|have|had)|['’]ve)*\s+(built|created|launched|made|developed)\s+(a|an|this|our|my)\b
    |\b(i|we)(['’]m|['’]re|\s+am|\s+are)\s+(building|launching|developing)\b
    |\bmy\s+(startup|saas|app|product|tool)\b|\b(co-?)?founder\s+(of|at|here)\b|\bdisclaimer:?\s+i\b
    |\b(free\s+trial|sign\s+up\s+(at|here)|dm\s+me|check\s+out\s+(my|our))\b""", re.I | re.X)
AGAINST = re.compile(r"""\b(not|never|isn['’]?t|wasn['’]?t)\s+(really\s+|been\s+)?(a|an)\s+(big\s+|real\s+)?(problem|issue|deal)\b
    |\b(already|easily)\s+(solved|automated|handled)\b|\bworks\s+(great|fine|perfectly|well)\b
    |\b(wouldn['’]?t|won['’]?t|not\s+going\s+to)\s+pay\b|\b(very|pretty|really|super)\s+(easy|simple)\s+to\b
    |\bno\s+(issues|problems)\b|\bnever\s+had\s+(a|an|any)\s+(problem|issue)s?\b""", re.I | re.X)
KIND = {"lost money": "cost", "lost time": "cost", "workaround": "workaround"}


def stem(word):
    for ending, instead in (("ations", ""), ("ation", ""), ("ings", ""), ("ing", ""), ("ies", "y"),
                            ("als", ""), ("al", ""), ("ers", ""), ("er", ""), ("ed", ""), ("es", ""),
                            ("s", ""), ("e", "")):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[:-len(ending)] + instead
    return word


def words(text):
    """[(stem, word as written)] without common words."""
    found = re.findall(r"[a-z][a-z0-9]+", text.lower())
    return [(stem(w), w) for w in found if w not in STOP and len(w) > 2]


def _near(need, have, reach=8):
    """Whether all the words in need appear within a few words of each other."""
    if not need or not need <= set(have):
        return False
    spots = [i for i, w in enumerate(have) if w in need]
    return any(need <= set(have[i:i + reach]) for i in spots)


def mark_terms(posts, terms):
    """Set each post's terms to those it really mentions, whichever search found it."""
    stems = {t: {s for s, _ in words(t)} for t in terms}
    for p in posts:
        title, text = [s for s, _ in words(p.title)], [s for s, _ in words(p.text)]
        p.terms = {t for t, need in stems.items() if _near(need, title) or _near(need, text)}


def _vectors(posts, terms):
    counts = {}
    for p in posts:
        body, title = [s for s, _ in words(p.text)], [s for s, _ in words(p.title)]
        c = Counter(body + title * 2)
        c.update(a + " " + b for seq in (body, title) for a, b in zip(seq, seq[1:]))
        counts[p.key] = c
    seen = Counter(w for c in counts.values() for w in c)
    # A term that fits nearly every post ("airbnb host" on a hosts' forum) says little.
    spread = Counter(t for p in posts for t in p.terms)
    weight = {t: 0.6 * min(1, math.log(len(posts) / n) / math.log(8)) for t, n in spread.items()}
    vectors = {}
    for p in posts:
        v = {w: (1 + math.log(n)) * math.log(1 + len(posts) / seen[w])
             for w, n in counts[p.key].items() if 2 <= seen[w] <= max(10, len(posts) * 0.25)}
        size = math.sqrt(sum(x * x for x in v.values())) or 1
        v = {w: x / size for w, x in v.items()}
        # A shared search term is the best hint that two posts are about the same thing.
        mine = sorted(t for t in p.terms if t in terms)
        v.update({f"term:{t}": weight[t] / math.sqrt(len(mine)) for t in mine})
        size = math.sqrt(sum(x * x for x in v.values())) or 1
        vectors[p.key] = {w: x / size for w, x in v.items()}
    return vectors


def _alike(a, b):
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(w, 0) for w, x in a.items())


def _centre(vectors):
    total = defaultdict(float)
    for v in vectors:
        for w, x in v.items():
            total[w] += x
    size = math.sqrt(sum(x * x for x in total.values())) or 1
    return {w: x / size for w, x in total.items()}


def cluster(posts, terms, closeness):
    """Join the two closest groups again and again until none are close enough."""
    vectors = _vectors(posts, set(terms))
    groups = {i: [p] for i, p in enumerate(posts)}
    centres = {i: vectors[p.key] for i, p in enumerate(posts)}
    near = {(i, j): _alike(centres[i], centres[j]) for i in centres for j in centres if i < j}
    near = {k: v for k, v in near.items() if v >= closeness}
    following = len(posts)
    while near:
        i, j = max(near, key=lambda k: (near[k], -k[0], -k[1]))
        groups[following] = groups.pop(i) + groups.pop(j)
        del centres[i], centres[j]
        near = {k: v for k, v in near.items() if i not in k and j not in k}
        centre = _centre(vectors[p.key] for p in groups[following])
        for k, other in centres.items():
            value = _alike(other, centre)
            if value >= closeness:
                near[(k, following)] = value
        centres[following] = centre
        following += 1
    return [(groups[i], centres[i]) for i in groups]


def _name(posts, centre):
    """A label made from the shared search term and the most typical words, as people wrote them."""
    written = defaultdict(Counter)
    for p in posts:
        for s, w in words(p.title + " " + p.text):
            written[s][w] += 1
    ranked = sorted(centre, key=lambda w: (-centre[w], w))
    term = next((w[5:] for w in ranked if w.startswith("term:")
                 and sum(w[5:] in p.terms for p in posts) * 2 >= len(posts)), "")
    used, typical = {s for s, _ in words(term)}, []
    for w in ranked:
        if w.startswith("term:") or " " in w or w in used:
            continue
        if len({p.person for p in posts if w in {s for s, _ in words(p.title + " " + p.text)}}) < 2:
            continue
        typical.append(written[w].most_common(1)[0][0])
        used.add(w)
        if len(typical) == (3 if term else 4):
            break
    label = f"{term}: {', '.join(typical)}" if term and typical else term or ", ".join(typical)
    return label[:1].upper() + label[1:]


def _quote(post, rules):
    """The most telling sentence, copied exactly, and what kind of evidence it is."""
    best = None
    for part in re.finditer(r"(?:[^.!?\n]|[.!?](?=\S))+[.!?]*", post.text):
        text = part.group().strip()
        if len(text) < 20:
            continue
        if AGAINST.search(text):
            points, kind = 2.5, "against"
        else:
            matched = [r for r in rules if re.search(r["pattern"], text, re.I)]
            points = sum(r["points"] for r in matched)
            kind = next((KIND[r["name"]] for r in matched if r["name"] in KIND), "pain")
        points += 1.5 * any({s for s, _ in words(t)} <= {s for s, _ in words(text)} for t in post.terms)
        if best is None or points > best[0]:
            best = (points, text[:250].strip(), kind)
    return best[1:] if best else (post.text[:250].strip(), "pain")


def problems(posts, rules, terms, settings):
    """Problems that at least two people describe, best supported first."""
    mark_terms(posts, terms)
    points = {p.key: analyze.score(p, rules)[0] for p in posts}

    def worth(p):
        return points[p.key] + 2 * bool(p.terms)

    # General sites wander off topic, so a post there must mention a search term. Forums are about the field.
    kept = [p for p in posts if points[p.key] >= settings["min_points"]
            and (p.terms or not p.source.startswith(("hackernews", "stackexchange")))]
    kept = sorted(kept, key=lambda p: (-worth(p), p.key))[:settings["max_posts"]]
    found = []
    for group, centre in cluster(kept, terms, settings["closeness"]):
        evidence = []
        for p in sorted(group, key=lambda p: (-worth(p), p.key)):
            quote, kind = _quote(p, rules)
            evidence.append({"quote": quote, "kind": kind, "person": p.person, "author": p.author,
                             "date": p.date, "url": p.url, "thread": f"{p.source}/{p.thread}",
                             "promo": bool(PROMO.search(p.text))})
        people, cap = analyze.support(evidence)
        if people < 2:
            continue
        found.append({"problem": _name(group, centre), "who": "", "summary": "", "evidence": evidence,
                      "reasons_it_could_fail": [], "first_test": "", "same_as": 0, "people": people,
                      # Nobody has judged whether these quotes mean what they seem to, so never "strong".
                      "rating": analyze.RATINGS[min(cap, 1)], "posts": [p.key for p in group]})
    found.sort(key=lambda l: (analyze.RATINGS.index(l["rating"]), l["people"]), reverse=True)
    return found[:settings["max_problems"]]
