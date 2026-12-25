#!/usr/bin/env python
"""agent.py against a GitHub that lives in memory: makes a chapter with the real Heart
voice, pauses in the middle of the next one, resumes, and forgets a removed book.
    tools/narrate/.venv/bin/python tools/narrate/test_agent.py        (about 30 s)"""
import base64, hashlib, json, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent

agent.WORK = tempfile.mkdtemp(prefix="narrator-test-")
agent.POLL, agent.PUSH_EVERY = .3, .5
fails = 0


def check(ok, what, extra=""):
    global fails
    fails += not ok
    print(("  ok   " if ok else "  FAIL ") + what, "" if ok else extra, flush=True)


class Fake:
    def __init__(self):
        self.blobs, self.main, self.mac, self.rev = {}, {}, {}, 0

    def blob(self, data):
        sha = hashlib.sha1(data).hexdigest()
        self.blobs[sha] = data
        return sha

    def put(self, name, obj):
        self.main[name] = self.blob(json.dumps(obj).encode())
        self.rev += 1

    def remove(self, name):
        del self.main[name]
        self.rev += 1

    def call(self, method, path, body=None, etag=None):
        if path.startswith("/contents/voice"):
            return (304, None, etag) if etag == self.rev else (200, [{"name": n, "sha": s} for n, s in self.main.items()], self.rev)
        raise AssertionError(path)

    def text(self, sha):
        return self.blobs[sha].decode()

    def replace_branch(self, branch, entries):
        self.mac = dict(entries)

    status = property(lambda self: json.loads(self.blobs[self.mac["status.json"]]) if self.mac else None)


def until(f, secs=60):
    end = time.time() + secs
    while time.time() < end:
        if f():
            return True
        time.sleep(.05)
    return False


g = Fake()
a = agent.Agent("x/y")
a.gh = g
line = "There are a lot of destructive myths about creativity, and this is line number {}, which takes a few seconds to say."
ch = lambda i, n: {"id": f"c{i}", "title": f"Chapter {i}", "words": n * 21, "chunks": [[k * 21, k * 21 + 21, line.format(k), 1] for k in range(n)]}
g.put("job-aaaaaa.json", {"title": "Test", "voice": "heart", "at": 1, "chapters": [ch(1, 3), ch(2, 40)]})
g.put("job-bbbbbb.json", {"title": "Bad voice", "voice": "../../etc", "chapters": [ch(1, 1)]})
threading.Thread(target=a.run, daemon=True).start()
J = lambda: (g.status or {}).get("jobs", {}).get("aaaaaa", {})

check(until(lambda: "c1" in J().get("done", {})), "the first chapter is made")
d = J()["done"]["c1"]
m = json.loads(g.blobs[d["m"]])
check(g.blobs[d["a"]][4:8] == b"ftyp" and m["words"] == 63 and [c[:2] for c in m["chunks"]] == [[0, 21], [21, 42], [42, 63]] and 10 < d["d"] < 40, "it is an .m4a with a matching word map", (m, d["d"]))
check(d["a"] in g.mac.values(), "the branch holds on to the audio")
check("bbbbbb" not in g.status["jobs"], "a job that isn't well formed is ignored")
check(until(lambda: .1 < J().get("frac", 0) < .9), "progress shows inside a chapter", J())
g.put("control.json", {"paused": ["aaaaaa"]})
check(until(lambda: J().get("state") == "paused", 10), "it pauses", J())
count = lambda: len(os.listdir(os.path.join(agent.WORK, "aaaaaa", "1")))
until(lambda: not a.now, 30)          # the lines being spoken when it was paused still finish
kept = count()
time.sleep(1.5)
check(0 < kept < 40 and kept == count(), f"nothing is made while paused, {kept} lines are kept")
made = []
speak = agent.Wire.speak
agent.Wire.speak = lambda self, t: made.extend(t) or speak(self, t)
g.put("control.json", {"paused": []})
check(until(lambda: J().get("state") == "done"), "it resumes and finishes", J())
check(len(made) == 40 - kept, f"only the missing {40 - kept} lines were made", len(made))
check(5 < a.speed("heart") < 60, f"it measured its own speed: {a.speed('heart')}x real time")
# links the iPhone shortcut left in iCloud
agent.SHARED = tempfile.mkdtemp(prefix="narrator-links-")
sent, call = {}, g.call
g.call = lambda method, path, body=None, etag=None: sent.__setitem__(path, base64.b64decode(body["content"]).decode()) if method == "PUT" else call(method, path, body, etag)
for name, t in (("20261225-080000.txt", "https://x.com/a/status/12345"), ("key.txt", "github_pat_secret"), (".20261225-080001.txt.icloud", "x")):
    with open(os.path.join(agent.SHARED, name), "w") as fh:
        fh.write(t)
check(until(lambda: not os.path.exists(os.path.join(agent.SHARED, "20261225-080000.txt")), 10), "a link saved on the phone is forwarded and taken off iCloud")
check(sent == {"/contents/articles/in-20261225-080000.txt": "https://x.com/a/status/12345"}, "and nothing else is, least of all the key", list(sent))
g.remove("job-aaaaaa.json")
check(until(lambda: "aaaaaa" not in g.status["jobs"] and len(g.mac) == 1, 10), "a removed book lets go of its audio", g.mac)
print("all ok" if not fails else f"{fails} failed")
os._exit(1 if fails else 0)
