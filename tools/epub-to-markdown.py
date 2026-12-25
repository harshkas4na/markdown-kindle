#!/usr/bin/env python3
"""Mechanically convert one chapter of an EPUB you own into the library's
markdown format — a small XHTML->Markdown transform in the spirit of pandoc or
Calibre, for format-shifting your own books into the reader.

It reads a single XHTML item straight out of the .epub zip and writes markdown.
Nothing is fetched or embedded from outside the file. Images are dropped on
this Python path (the in-browser importer keeps small figures as data URLs).

Usage:
    python3 tools/epub-to-markdown.py \
        --epub public/raw-books/vdoc.pub_show-your-work.epub \
        --item OEBPS/chapter-1.xhtml \
        --out library/02-books/show-your-work/01-you-dont-have-to-be-a-genius.md \
        --title "You Don't Have to Be a Genius" --number 1
"""
import argparse
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path

HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
SKIP = {"script", "style", "head", "title", "svg", "math"}
VOID = {"br", "hr", "img", "input", "meta", "link", "col", "wbr", "area", "base", "source", "embed"}
# tags that end the paragraph being collected, on the way in and on the way out
BLOCKS = HEADINGS | {"p", "div", "section", "article", "aside", "header", "footer", "nav", "main", "body",
                     "figure", "figcaption", "dl", "dt", "dd", "address", "center", "blockquote",
                     "ul", "ol", "li", "table", "tr", "td", "th", "pre", "hr"}
EMPHASIS = {"em": "*", "i": "*", "cite": "*", "strong": "**", "b": "**"}
QUOTE_CLASS_RE = re.compile(r"\b(q|qatt|quote|epigraph)\b", re.I)
# a paragraph that merely starts like a list item, heading or quote stays a paragraph
GUARD_RE = re.compile(r"^(#{1,6}|[>+-]|\d+[.)])(?=\s)")


class _Converter(HTMLParser):
    """Walks the document once and collects (kind, text, depth) blocks.

    kind: h1..h6, p, li (with its marker), pre, table, hr. depth: list nesting.
    quote: the block sits inside a quotation.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []        # [{"kind", "text", "quote", "depth"}]
        self.buf = []
        self.kind = "p"
        self.quote = 0          # how many quoting elements are open
        self.quoting = []       # per open <p>/<div>/<blockquote>: does it quote?
        self.lists = []         # [["ul"|"ol", items so far]]
        self.marker = None      # marker of an <li> whose first text is still to come
        self.skip = 0
        self.pre = 0
        self.table = None       # rows of the open table
        self.nested = 0         # tables inside that table are flattened into its cells

    # -- text
    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data if self.pre else re.sub(r"\s+", " ", data))

    def take(self):
        text = "".join(self.buf)
        self.buf = []
        if self.pre:
            return text.strip("\n")
        text = re.sub(r" *\n *", "\n", re.sub(r" +", " ", text)).strip()
        # emphasis left empty by dropped images/anchors, and spaces just inside the stars
        text = re.sub(r"\x01(\*{1,2})(\s*)\x02\1", r"\2", text)
        text = re.sub(r"\x01(\*{1,2})(\s+)", r"\2\1", text)
        text = re.sub(r"(\s+)\x02(\*{1,2})", r"\2\1", text)
        return re.sub(r"[\x01\x02]", "", text).strip()

    def flush(self):
        if self.table is not None:
            return              # cells collect their own text
        text = self.take()
        if not text.strip():
            return
        kind = self.kind
        if kind == "p":
            text = GUARD_RE.sub(lambda m: "\\" + m.group(0) if m.group(0)[0] in "#>+-"
                                else m.group(0)[:-1] + "\\" + m.group(0)[-1], text)
        depth = len(self.lists)
        if self.lists and self.marker is not None:
            text = self.marker + " " + text.replace("\n", " ")
            kind, self.marker = "li", None
        elif kind in HEADINGS:
            text = text.replace("\n", " ")
        self.blocks.append({"kind": kind, "text": text, "quote": self.quote > 0, "depth": depth})

    # -- tags
    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += tag not in VOID
            return
        if self.skip:
            return
        if tag == "br":
            self.buf.append("\n" if self.table is None else " ")
            return
        if tag in EMPHASIS and not self.pre:
            self.buf.append("\x01" + EMPHASIS[tag])
            return
        if tag not in BLOCKS:
            return
        self.flush()
        if tag == "table":
            if self.table is None:
                self.table = []
            else:
                self.nested += 1
        elif self.table is not None:
            if not self.nested:
                if tag == "tr":
                    self.table.append([])
                elif tag in ("td", "th"):
                    self.buf = []
            if self.buf:
                self.buf.append(" ")
        elif tag == "hr":
            self.blocks.append({"kind": "hr", "text": "---", "quote": False, "depth": 0})
        elif tag in HEADINGS:
            self.kind = tag
        elif tag == "pre":
            self.pre, self.kind = 1, "pre"
        elif tag in ("ul", "ol"):
            self.lists.append([tag, 0])
        elif tag == "li":
            if not self.lists:
                self.lists.append(["ul", 0])
            self.lists[-1][1] += 1
            self.marker = "-" if self.lists[-1][0] == "ul" else f"{self.lists[-1][1]}."
        elif tag in ("p", "div", "blockquote"):
            cls = dict(attrs).get("class") or ""
            quotes = tag == "blockquote" or bool(QUOTE_CLASS_RE.search(cls))
            self.quoting.append((tag, quotes))
            self.quote += quotes

    def handle_startendtag(self, tag, attrs):
        if tag in SKIP:
            return
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag in VOID:
            return
        if tag in EMPHASIS and not self.pre:
            self.buf.append("\x02" + EMPHASIS[tag])
            return
        if tag not in BLOCKS:
            return
        if self.table is not None:
            if tag == "table":
                if self.nested:
                    self.nested -= 1
                else:
                    self.end_table()
            elif tag in ("td", "th") and not self.nested:
                if not self.table:
                    self.table.append([])
                self.table[-1].append(self.take().replace("\n", " ").replace("|", "\\|"))
            else:
                self.buf.append(" ")
            return
        self.flush()
        if tag in HEADINGS:
            self.kind = "p"
        elif tag == "pre":
            self.pre, self.kind = 0, "p"
        elif tag in ("ul", "ol") and self.lists:
            self.lists.pop()
            self.marker = None
        elif tag == "li":
            self.marker = None
        elif tag in ("p", "div", "blockquote"):
            for i in range(len(self.quoting) - 1, -1, -1):
                if self.quoting[i][0] == tag:
                    self.quote -= self.quoting.pop(i)[1]
                    break

    def end_table(self):
        rows, self.table = [r for r in self.table if any(r)], None
        self.buf = []
        if not rows:
            return
        cols = max(map(len, rows))
        if cols < 2 or len(rows) < 2:       # a layout table: just its text
            for r in rows:
                self.blocks.append({"kind": "p", "text": " ".join(filter(None, r)).replace("\\|", "|"),
                                    "quote": self.quote > 0, "depth": 0})
            return
        lines = ["| " + " | ".join(r + [""] * (cols - len(r))) + " |" for r in rows]
        lines.insert(1, "|" + " --- |" * cols)
        self.blocks.append({"kind": "table", "text": "\n".join(lines), "quote": False, "depth": 0})


def convert(xhtml: str, title: str | None, number: int | None) -> str:
    body = re.search(r"<body[^>]*>(.*)</body>", xhtml, re.S | re.I)
    body = body.group(1) if body else xhtml
    c = _Converter()
    c.feed(body.replace("\r\n", "\n").replace("\r", "\n"))
    c.close()
    c.flush()

    out: list[str] = []
    if title:
        out.append(f"# {number}. {title}" if number else f"# {title}")
    prev = None
    for b in c.blocks:
        kind, text = b["kind"], b["text"]
        if kind in HEADINGS:
            text = "#" * int(kind[1]) + " " + text
        elif kind == "pre":
            text = f"```\n{text}\n```"
        elif kind == "p":
            text = text.replace("\n", "  \n")       # a line break the author put there
        if b["depth"]:                              # list items, and paragraphs inside them
            pad = "  " * (b["depth"] - 1) + ("" if kind == "li" else "  ")
            text = "\n".join(pad + ln for ln in text.split("\n"))
        if b["quote"]:
            text = "\n".join("> " + ln if ln else ">" for ln in text.split("\n"))
        if prev and kind == "li" and prev["kind"] == "li" and prev["quote"] == b["quote"]:
            out[-1] += "\n" + text                  # items of one list stay together
        elif prev and prev["quote"] and b["quote"]:
            out[-1] += "\n>\n" + text               # so do the paragraphs of one quotation
        else:
            out.append(text)
        prev = b
    return "\n\n".join(out).strip() + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--epub", required=True, type=Path)
    ap.add_argument("--item", required=True, help="path of the XHTML item inside the epub zip")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--title")
    ap.add_argument("--number", type=int)
    args = ap.parse_args()

    with zipfile.ZipFile(args.epub) as z:
        xhtml = z.read(args.item).decode("utf-8", "replace")
    md = convert(xhtml, args.title, args.number)
    args.out.write_text(md, encoding="utf-8")
    # Report metadata only — never echo the converted body.
    print(f"wrote {args.out} — {len(md.splitlines())} lines, {len(md)} chars")


if __name__ == "__main__":
    main()
