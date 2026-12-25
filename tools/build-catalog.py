#!/usr/bin/env python3
"""Build catalog/ — the free books the reader's Discover page can find and import.

    python3 tools/build-catalog.py            # about 4 minutes the first time, needs `gh`
    python3 tools/build-catalog.py --fresh    # list everything again (new books)

Two libraries, both free to read and share, both reachable from a phone because GitHub
serves their files to any page:

    Standard Ebooks (github.com/standardebooks)   about 1,500 classics, carefully edited
    Project Gutenberg, as mirrored by GITenberg   everything else, English titles only

Output (loaded by the reader when Discover is opened, not part of index.html):
    catalog/picks.json   what the page shows before you search
    catalog/books.json   every book, for searching

Rows are arrays to keep the files small:
    Standard Ebooks  [repo, title, author]
    Gutenberg        [number, repo name or 0, title, author, shelves, rank]
        repo name 0: it is the title written the usual way (see repo_of; the reader has the same rule)
        shelves: indexes into "shelves", as one string of base-36 digits
"""
import csv, gzip, html, json, os, re, subprocess, sys, unicodedata
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, ".tmp", "catalog")
OUT = os.path.join(ROOT, "catalog")
DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
# Gutenberg's own categories, in the order the page shows them
SHELVES = ["Classics of Literature", "Science-Fiction & Fantasy", "Crime, Thrillers and Mystery", "Adventure", "Philosophy & Ethics",
           "Short Stories", "Humour", "Romance", "Historical Novels", "Children & Young Adult Reading", "Mythology, Legends & Folklore",
           "Biographies", "Essays, Letters & Speeches", "Psychiatry/Psychology", "Economics", "Politics", "History - Ancient",
           "History - Warfare", "Travel Writing", "Poetry", "Plays/Films/Dramas", "Religion/Spirituality", "Engineering & Technology",
           "Science - Physics", "Science - Biology", "Health & Medicine", "How To ...", "Cooking & Drinking", "Art", "Russian Literature",
           "French Literature", "German Literature"]
NICE = {"Science-Fiction & Fantasy": "Science fiction & fantasy", "Crime, Thrillers and Mystery": "Crime & mystery", "Classics of Literature": "Classics",
        "Philosophy & Ethics": "Philosophy", "Children & Young Adult Reading": "Children & young adult", "Psychiatry/Psychology": "Psychology",
        "Plays/Films/Dramas": "Plays", "Religion/Spirituality": "Religion & spirituality", "Engineering & Technology": "Engineering",
        "History - Ancient": "Ancient history", "History - Warfare": "War", "Science - Physics": "Physics", "Science - Biology": "Biology",
        "How To ...": "How to", "Mythology, Legends & Folklore": "Myths & folklore", "Essays, Letters & Speeches": "Essays & letters"}


def listing(org, folder, fresh):
    d = os.path.join(CACHE, folder)
    os.makedirs(d, exist_ok=True)
    n = int(subprocess.run(["gh", "api", f"search/repositories?q=org:{org}&per_page=1", "--jq", ".total_count"],
                           capture_output=True, text=True, check=True).stdout)      # (the org's own count stops at 50,000)

    def page(p):
        f = os.path.join(d, str(p))
        if fresh or not os.path.exists(f) or p == n // 100 + 1:
            r = subprocess.run(["gh", "api", f"orgs/{org}/repos?per_page=100&page={p}&type=public&sort=created&direction=asc", "--jq",
                                '.[] | [.name, .description // "", .default_branch, .size] | @tsv'], capture_output=True, text=True)
            if r.returncode:
                sys.exit(f"{org} page {p}: {r.stderr.strip()}")
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(r.stdout)
        with open(f, encoding="utf-8") as fh:
            return [ln.rstrip("\n").split("\t") for ln in fh]
    with ThreadPoolExecutor(8) as ex:
        return [row for rows in ex.map(page, range(1, n // 100 + 2)) for row in rows if len(row) >= 2]


def fetch(url, name, fresh):
    f = os.path.join(CACHE, name)
    if fresh or not os.path.exists(f):
        subprocess.run(["curl", "-sSfL", "--max-time", "180", "-o", f, url], check=True)
    return f


def repo_of(title):
    """The name GITenberg usually gives a book's repo (without the _number)."""
    return re.sub(r"^-|-$", "", re.sub(r"[^A-Za-z0-9.]+", "-", title))[:RULE_MAX]


RULE_MAX = 100


def author_of(s):
    """'Whitman, Walt, 1819-1892; Someone [Editor]' -> 'Walt Whitman'"""
    first = next((a for a in s.split(";") if "[" not in a), s.split(";")[0])
    parts = [p.strip() for p in re.sub(r"\[.*?\]|\(.*?\)", "", first).split(",")]
    parts = [p for p in parts if p and not re.search(r"\d{2,}|BCE?|^active\b", p)]
    return " ".join(reversed(parts[:2])) if len(parts) > 1 else (parts[0] if parts else "")


def main():
    fresh = "--fresh" in sys.argv
    os.makedirs(CACHE, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    se = []
    for row in listing("standardebooks", "se", fresh):
        m = re.match(r"Epub source for the Standard Ebooks edition of (.+), by (.+)$", row[1].strip())
        if m:
            se.append([row[0], m.group(1), m.group(2)])
    se.sort(key=lambda r: r[1].lower())

    repos = {}
    for row in listing("GITenberg", "git", fresh):
        m = re.search(r"^(.*)_(\d+)$", row[0])
        if m:
            repos.setdefault(int(m.group(2)), m.group(1))

    with open(fetch("https://www.gutenberg.org/browse/scores/top", "top.html", fresh), encoding="utf-8") as fh:
        page = fh.read()
    order = []
    for part in ("books-last30", "books-last7", "books-last1"):
        block = page.split(f'id="{part}"', 1)[1].split("</ol>", 1)[0]
        order += [int(x) for x in re.findall(r'href="/ebooks/(\d+)"', block)]
    popular = list(dict.fromkeys(order))

    pg, usual = [], 0
    with gzip.open(fetch("https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz", "pg.csv.gz", fresh), "rt", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            n = int(r["Text#"])
            if r["Type"] != "Text" or r["Language"] != "en" or n not in repos:
                continue
            title = re.sub(r"\s+", " ", r["Title"]).strip()
            marks = r["Bookshelves"]
            cats = {c.strip()[10:] for c in marks.split(";") if c.strip().startswith("Category: ")}
            # what to show first among equals: widely read, then on somebody's list of good books, then the rest
            rank = 3 if n in popular else 2 if re.search(r"Best Books|Harvard Classics|Bestsellers|Banned Books|Nobel", marks) else 1 if "Classics of Literature" in cats else 0
            name = repos[n]
            same = name == repo_of(title)
            usual += same
            pg.append([n, 0 if same else name, title, author_of(html.unescape(r["Authors"])),
                       "".join(DIGITS[i] for i, s in enumerate(SHELVES) if s in cats), rank])
    byid = {b[0]: b for b in pg}
    shelves = [NICE.get(s, s) for s in SHELVES]

    # before a search: this month's most read, and the best-ranked of every shelf
    place = {n: i for i, n in enumerate(popular)}
    best = lambda i: [b for b in sorted((b for b in pg if DIGITS[i] in b[4]), key=lambda b: (-b[5], place.get(b[0], 999), b[0]))][:24]
    picks = {"v": 1, "shelves": shelves, "popular": [byid[n] for n in popular if n in byid][:60],
             "byShelf": [[b[0] for b in best(i)] for i in range(len(SHELVES))], "counts": {"se": len(se), "pg": len(pg)}}
    used = {n for row in picks["byShelf"] for n in row} - {b[0] for b in picks["popular"]}
    picks["more"] = [byid[n] for n in sorted(used)]
    picks["se"] = se
    for name, data in (("picks.json", picks), ("books.json", {"v": 1, "pg": pg})):
        with open(os.path.join(OUT, name), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        raw = open(os.path.join(OUT, name), "rb").read()
        print(f"catalog/{name}: {len(raw)/1e6:.2f} MB, {len(gzip.compress(raw))/1e6:.2f} MB on the wire")
    print(f"{len(se)} Standard Ebooks, {len(pg)} Gutenberg books in English ({usual*100//len(pg)}% with the usual repo name)")


if __name__ == "__main__":
    main()
