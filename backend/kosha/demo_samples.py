"""What a demo's library is organised into, built from its bundle alone: no
model is called and the same bundle always gives the same result.

`from_v1` turns the tags of a bundle written before categories (version 1) into
categories. `with_samples` adds what a visitor needs to see every screen at
work: two facets, a few unsorted posts with near misses, a trial run that moves
some posts, and three open questions.
"""
import uuid
from collections import defaultdict

EVERY_UNSORTED = 10  # one post in this many starts without a category
UNPLACED_TARGET = 5  # of those, how many have no facet either: they are what Uncategorized shows
NEAR_MISS_PROBS = (0.74, 0.58, 0.41)  # how sure the classifier was of the categories nearest to an unsorted post
EVERY_MOVED = 12  # and one in this many is somewhere else in the trial
MAX_CATEGORIES = 2
LONG_READ_CHARS, QUICK_READ_CHARS = 1500, 280
TRIAL_NAME = "Trial: second look at the unsorted posts"

FORMATS = (("video", "Video", "A post whose main content is a video."),
           ("repository", "Repository", "Links to source code on GitHub or a similar host."),
           ("paper", "Paper", "Links to a research paper."),
           ("article", "Article", "Links to an article, a blog post or a documentation page."),
           ("post", "Post", "Everything is in the post itself; it links nowhere."))
LENGTHS = (("quick", "Quick", f"Up to {QUICK_READ_CHARS} characters of text."),
           ("medium", "Medium", f"Between {QUICK_READ_CHARS} and {LONG_READ_CHARS} characters of text."),
           ("long", "Long", f"More than {LONG_READ_CHARS} characters of text."))
CODE_HOSTS = ("github.com", "gitlab.com", "huggingface.co")
PAPER_HOSTS = ("arxiv.org", "openreview.net", "aclanthology.org")


def _stable(*parts: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "kosha-demo/" + "/".join(parts)))


def from_v1(bundle: dict) -> dict:
    """The same items with their tags as categories: at most two to an item,
    the main one first, and never a category together with one above it."""
    tags = {t["id"]: t for t in bundle["tags"]}
    parents = {t["parent_id"] for t in tags.values()}

    def path(tag: dict) -> list[str]:
        return [*(path(tags[tag["parent_id"]]) if tag["parent_id"] in tags else []), tag["name"]]

    def above(tag: dict) -> set[int]:
        return {tag["parent_id"], *above(tags[tag["parent_id"]])} if tag["parent_id"] in tags else set()

    paths = {i: path(t) for i, t in tags.items()}
    stable = {i: _stable("category", *p) for i, p in paths.items()}
    categories = [{"stable_id": stable[t["id"]], "parent": stable.get(t["parent_id"]), "name": t["name"], "scorable": True,
                   "description": " ".join((t["description"] or "").split()) or (
                       f"Everything about {t['name']}, across the categories inside it." if t["id"] in parents else
                       f"Posts about {t['name']}" + (f", as part of {paths[t['id']][-2]}." if len(paths[t["id"]]) > 1 else ".")),
                   "color": t["color"], "sort": t["sort"], "status": "approved", "origin": "import"}
                  for t in sorted(tags.values(), key=lambda t: (len(paths[t["id"]]), t["sort"], t["name"]))]
    rows = defaultdict(list)
    for row in bundle["item_tags"]:
        rows[row["item_id"]].append(row)
    filed = []
    for item_id, held in sorted(rows.items()):
        held.sort(key=lambda r: (("primary", "secondary", "other").index(r["role"]), -(r["confidence"] or 0), r["tag_id"]))
        kept: list[dict] = []
        for row in held:
            related = any(row["tag_id"] in above(tags[k["tag_id"]]) or k["tag_id"] in above(tags[row["tag_id"]]) for k in kept)
            if not related and len(kept) < MAX_CATEGORIES:
                kept.append(row)
        # A tag beneath a kept one says more than the kept one.
        for n, k in enumerate(kept):
            kept[n] = next((r for r in held if k["tag_id"] in above(tags[r["tag_id"]])), k)
        filed += [{"item_id": item_id, "category": stable[r["tag_id"]], "role": role, "confidence": r["confidence"],
                   "source": "import" if r["attached_by"] != "agent" else "classifier" if r["confidence"] is not None else "agent"}
                  for r, role in zip(kept, ("primary", "secondary"))]
    kept = {k: v for k, v in bundle.items() if k not in ("tags", "item_tags")}
    active = {"active": True, "name": "main-initial", "strategy": "import", "max_categories": MAX_CATEGORIES, "categories": categories, "filed": filed}
    return with_samples({**kept, "version": 2, "organization": {"runs": [active]}})


def _format(item: dict, domains: set[str]) -> str:
    on = lambda hosts: any(d == h or d.endswith("." + h) for d in domains for h in hosts)  # noqa: E731
    return ("video" if "video" in (item["content_types"] or []) else "repository" if on(CODE_HOSTS) else "paper" if on(PAPER_HOSTS)
            else "article" if domains else "post")


def _facet(slug: str, name: str, description: str, values, sort: int) -> dict:
    return {"stable_id": _stable("facet", slug), "slug": slug, "name": name, "description": description, "selection": "single", "color": None, "sort": sort,
            "values": [{"stable_id": _stable("facet", slug, v), "slug": v, "name": n, "description": d, "scorable": True, "sort": i}
                       for i, (v, n, d) in enumerate(values)]}


def _nearest(home: str, filled: list[str], parent: dict[str, str | None]) -> list[str]:
    """The categories an unsorted post came close to: the one it was taken out
    of, then those beside it, then those of the same branch, then any other.
    None of them is above or beneath the first."""
    def line(category: str) -> list[str]:  # it and those above it, the top one last
        return [category, *(line(parent[category]) if parent[category] else [])]

    others = [c for c in filled if c not in line(home) and home not in line(c)]
    others.sort(key=lambda c: (parent[c] != parent[home], line(c)[-1] != line(home)[-1]))
    return [home, *others][:len(NEAR_MISS_PROBS)]


def with_samples(bundle: dict) -> dict:
    """The bundle with facets, unsorted posts, a trial run and questions added to its active run."""
    active = bundle["organization"]["runs"][0]
    names = {c["stable_id"]: c["name"] for c in active["categories"]}
    parent = {c["stable_id"]: c["parent"] for c in active["categories"]}
    filled = sorted({f["category"] for f in active["filed"]}, key=lambda s: (names[s], s))
    siblings = {s: [o for o in filled if o != s and parent[o] == parent[s]] or [o for o in filled if o != s] for s in filled}
    saved = [i for i in bundle["items"] if i["is_saved"]]
    domains = defaultdict(set)
    for link in bundle["links"]:
        if link["domain"]:
            domains[link["item_id"]].add(link["domain"])
    active["facets"] = [_facet("format", "Format", "What kind of thing the post is or links to.", FORMATS, 0),
                        _facet("length", "Length", "How much there is to read in the post itself.", LENGTHS, 1)]
    by_item = defaultdict(list)
    for row in active["filed"]:
        by_item[row["item_id"]].append(row)
    placed = sorted(i for i, rows in by_item.items() if siblings[rows[0]["category"]])
    unsorted = set(placed[EVERY_UNSORTED - 1::EVERY_UNSORTED])
    unplaced = set(sorted(unsorted)[:UNPLACED_TARGET])
    moved = [i for i in placed if i not in unsorted][EVERY_MOVED - 1::EVERY_MOVED]
    home = {i: by_item[i][0]["category"] for i in placed}
    active["evaluated"] = [{"item_id": i["id"], "near_misses": [[s, p] for s, p in zip(_nearest(home[i["id"]], filled, parent), NEAR_MISS_PROBS)]
                            if i["id"] in unsorted else []} for i in saved]
    active["faceted"] = []
    for item in (i for i in saved if i["id"] not in unplaced):
        chars = len(item["body"] or "")
        length = "quick" if chars <= QUICK_READ_CHARS else "medium" if chars <= LONG_READ_CHARS else "long"
        active["faceted"] += [{"item_id": item["id"], "value": _stable("facet", *v), "source": "classifier", "confidence": 0.95}
                              for v in (("format", _format(item, domains[item["id"]])), ("length", length))]
    active["filed"] = [f for f in active["filed"] if f["item_id"] not in unsorted]

    trial = {**active, "active": False, "name": TRIAL_NAME, "strategy": "classify the unsorted posts again", "evaluated": [{**e, "near_misses": []} for e in active["evaluated"]]}
    trial["filed"] = [{**f, "category": siblings[f["category"]][0], "source": "classifier", "confidence": 0.84}
                      if f["item_id"] in moved and f["role"] == "primary" else f for f in active["filed"]
                      # A post moved onto its own second category keeps one of the two.
                      if not (f["item_id"] in moved and f["role"] == "secondary" and siblings[home[f["item_id"]]][0] == f["category"])]
    trial["filed"] += [{"item_id": i, "category": home[i], "role": "primary", "source": "classifier", "confidence": 0.83 if n % 3 == 0 else 0.93}
                       for n, i in enumerate(sorted(unsorted))]
    bundle["organization"]["runs"] = [active, trial]
    bundle["organization"]["questions"] = _questions(active, names, siblings, home, sorted(unsorted), saved)
    return bundle


def _questions(active: dict, names: dict, siblings: dict, home: dict, unsorted: list[int], saved: list[dict]) -> list[dict]:
    asked = []
    if unsorted:
        first = home[unsorted[0]]
        other = siblings[first][0]
        asked.append({"question": f"Where should posts about both {names[first]} and {names[other]} go?", "kind": "single",
                      "context_summary": f"{len(unsorted)} posts came close to a category without fitting one well enough.",
                      "options": [{"label": f"{names[first]} first", "description": f"Main category {names[first]}, with {names[other]} as the second."},
                                  {"label": f"{names[other]} first", "description": f"Main category {names[other]}, with {names[first]} as the second."},
                                  {"label": "Keep them apart", "description": "One category each: whichever the post is mostly about."}],
                      "sample_item_ids": unsorted[:3]})
    asked.append({"question": "Which kinds of posts are worth keeping even when they are very short?", "kind": "multi",
                  "context_summary": "Short posts give the classifier little to read, so they are the ones it is least sure about.",
                  "options": [{"label": "Links to code", "description": "A repository or a demo, whatever the post says about it."},
                              {"label": "Links to papers", "description": "The post is a pointer; the paper is what you saved."},
                              {"label": "Videos", "description": "The words are in the video."},
                              {"label": "One-line opinions", "description": "Nothing linked, just the thought."}],
                  "sample_item_ids": [i["id"] for i in saved if len(i["body"] or "") <= QUICK_READ_CHARS][:3]})
    asked.append({"question": "What are you working on now that these posts should help with?", "kind": "text", "options": [], "sample_item_ids": [],
                  "context_summary": "An answer in your own words helps to choose between two categories that both fit."})
    return asked
