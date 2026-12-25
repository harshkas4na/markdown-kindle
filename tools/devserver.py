"""The little web server behind `build-reader.py --serve` and `import-book.py --serve`.

Python's own handler is almost enough; this adds three things:
  * byte ranges — Safari refuses to play audio from a server without them, and
    seeking in a studio chapter needs them everywhere;
  * no caching, so a rebuild is always what you see;
  * it serves the reader and its files only. tools/access-config.json (the site
    key), .git and dot-files stay private, which matters with --lan.
"""
import http.server
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_private(path):
    """True for a file system path the server must not hand out."""
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(ROOT))
    parts = rel.split(os.sep)
    # lower-cased: macOS would happily open TOOLS/ or .GIT/ too
    return rel != "." and (parts[0].lower() == "tools" or any(p.startswith(".") for p in parts))


class ReaderHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".m4a": "audio/mp4", ".webmanifest": "application/manifest+json"}

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_head(self):
        path = self.translate_path(self.path)
        if is_private(path):
            self.send_error(404)
            return None
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if not m or not any(m.groups()) or not os.path.isfile(path):
            return super().send_head()
        size = os.path.getsize(path)
        if m.group(1):
            start, end = int(m.group(1)), int(m.group(2) or size - 1)
        else:
            start, end = max(0, size - int(m.group(2))), size - 1
        end = min(end, size - 1)
        if start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        fh = open(path, "rb")
        fh.seek(start)
        self._left = end - start + 1
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(self._left))
        self.end_headers()
        return fh

    def copyfile(self, source, outputfile):
        left, self._left = getattr(self, "_left", None), None
        try:
            if left is None:
                return super().copyfile(source, outputfile)
            while left > 0:
                buf = source.read(min(65536, left))
                if not buf:
                    break
                outputfile.write(buf)
                left -= len(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the player moved on to another range
