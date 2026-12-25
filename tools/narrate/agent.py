#!/usr/bin/env python
"""The Mac's side of "Audiobooks" in the reader: makes audio for a book when the phone asks.

There is no server and no open port. Phone and Mac meet in the private GitHub repo that
"Sync my devices" already uses:

    voice/job-<id>.json   main branch, written by the phone: one book, its chapters already
                          cut into the lines to speak (the reader's own plan, so the
                          highlight follows the voice; imported books work the same way)
    voice/control.json    main branch, written by the phone: which books are paused, or tried again
    status.json, audio/   branch "mac", written here: progress, and the finished chapters.
                          The branch is one commit that is replaced each time, so the repo
                          doesn't grow; removing a book on the phone lets its audio go.

It also carries links saved with the "Save to Library" iPhone shortcut
(tools/save-shortcut.py) from the shortcut's iCloud folder to articles/ in the same repo,
for when the phone could not send them itself. The reader turns them into articles.

Every spoken line is kept in ~/Library/Caches/library-narrator until its chapter is done, so
a pause, a restart or a closed lid costs nothing.

    tools/narrate/.venv/bin/python tools/narrate/agent.py --setup    once: makes the private
                          repo if there is none, and starts this at every login
    ... agent.py                run in the terminal instead
    ... agent.py --stop         stop it and don't start it at login
"""
import base64, json, os, plistlib, re, shutil, ssl, subprocess, sys, threading, time, traceback
import urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import narrate  # the studio engine, the chapter joiner

CONFIG = os.path.join(HERE, "agent.json")
WORK = os.path.expanduser("~/Library/Caches/library-narrator")
LABEL = "me.harshkasana.library-narrator"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
ANE = os.path.expanduser("~/PROJECTS/PERSONAL-PROJECTS/screen-tutor/stt/.build/release/ane")   # Buddy's voice
SHARED = os.path.expanduser("~/Library/Mobile Documents/iCloud~is~workflow~my~workflows/Documents/library")
POLL, PUSH_EVERY, HEARTBEAT = 8, 12, 240      # seconds
LOW_BATTERY = 25

# speed: seconds of speech per second of work, measured on an M3; replaced by what this Mac really does
VOICES = {
    "heart":  {"label": "Heart", "about": "Buddy's voice. Clear and quick", "speed": 11.0},
    "alba":   {"label": "Alba", "about": "The most human of the quick ones, a relaxed woman", "speed": 2.8},
    "marius": {"label": "Marius", "about": "The same engine, a relaxed man", "speed": 2.8},
    "ryan":   {"label": "Ryan", "about": "Studio quality, best left overnight", "speed": 0.67},
}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- GitHub

class GitHub:
    """The few calls needed, with the token `gh` already holds (kept in memory only)."""
    def __init__(self, repo):
        self.repo, self.token = repo, None
        import certifi
        self.ctx = ssl.create_default_context(cafile=certifi.where())

    def call(self, method, path, body=None, etag=None):
        """-> (status, json or None, etag). 304 and 404 are answers, not errors."""
        if not self.token:
            self.token = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()
        h = {"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json", "User-Agent": "library-narrator"}
        if etag:
            h["If-None-Match"] = etag
        req = urllib.request.Request(f"https://api.github.com/repos/{self.repo}{path}", method=method, headers=h,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=120, context=self.ctx) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None, r.headers.get("ETag")
        except urllib.error.HTTPError as e:
            if e.code in (304, 404):
                return e.code, None, etag
            if e.code == 401:
                self.token = None
            raise

    def text(self, sha):
        return base64.b64decode(self.call("GET", f"/git/blobs/{sha}")[1]["content"]).decode()

    def blob(self, data):
        return self.call("POST", "/git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})[1]["sha"]

    def replace_branch(self, branch, entries):
        """Make `branch` a single commit holding exactly `entries` = [(path, blob sha)]."""
        tree = self.call("POST", "/git/trees", {"tree": [{"path": p, "mode": "100644", "type": "blob", "sha": s} for p, s in entries]})[1]["sha"]
        commit = self.call("POST", "/git/commits", {"message": "narrator status", "tree": tree, "parents": []})[1]["sha"]
        try:
            if self.call("PATCH", f"/git/refs/heads/{branch}", {"sha": commit, "force": True})[0] != 404:
                return
        except urllib.error.HTTPError as e:
            if e.code != 422:      # "Reference does not exist"
                raise
        self.call("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit})


# ---------------------------------------------------------------- voices

class Wire:
    """Buddy's Neural Engine voice: a process that takes and gives JSON lines."""
    sr = 24000
    group = 6

    def __init__(self):
        self.p = subprocess.Popen([ANE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.n = 0
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("the Neural Engine voice did not start")
            if json.loads(line).get("event") == "ready":
                return

    def speak(self, texts):
        import numpy as np
        first, out = self.n, [b""] * len(texts)
        for t in texts:
            self.p.stdin.write(json.dumps({"id": self.n, "text": t}) + "\n")
            self.n += 1
        self.p.stdin.flush()
        left = len(texts)
        while left:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("the Neural Engine voice stopped")
            m = json.loads(line)
            if m.get("id", -1) < first:
                continue
            if "pcm" in m:
                out[m["id"] - first] += base64.b64decode(m["pcm"])
            if m.get("done"):
                left -= 1
        return [np.frombuffer(b, dtype="<i2").astype(np.float32) / 32768 for b in out]

    def close(self):
        self.p.kill()


class Mlx:
    """Kokoro or Pocket TTS on the GPU, one line at a time."""
    group = 3

    def __init__(self, model, voice, **kw):
        from mlx_audio.tts.utils import load_model
        self.m, self.voice, self.kw = load_model(model), voice, kw
        self.sr = int(getattr(self.m, "sample_rate", 24000))

    def speak(self, texts):
        import numpy as np
        return [np.concatenate([np.asarray(r.audio, dtype=np.float32).reshape(-1) for r in self.m.generate(text=t, voice=self.voice, **self.kw)])
                for t in texts]

    def close(self):
        self.m = None


class Studio:
    """narrate.py's engine: batches, and Whisper listens back to every line."""
    group = 24

    def __init__(self, voice):
        self.e, self.check = narrate.Engine(voice), narrate.Checker()
        self.e.load()
        self.sr = self.e.sr

    def speak(self, texts):
        got = narrate.synth_pool(self.e, [(i, {"text": t}) for i, t in enumerate(texts)], self.check)
        return [got[i] for i in range(len(texts))]

    def close(self):
        self.e = self.check = None


def engine(voice):
    if voice == "heart":
        return Wire() if os.path.exists(ANE) else Mlx("mlx-community/Kokoro-82M-bf16", "af_heart", lang_code="a")
    if voice in ("alba", "marius"):
        return Mlx("mlx-community/pocket-tts", voice)
    return Studio(voice)


# ---------------------------------------------------------------- the work

JOB_FILE = re.compile(r"^job-([a-z0-9]{6,24})\.json$")


def clean_job(jid, raw):
    """A job as this program needs it, or None. It is data from outside: check every field."""
    try:
        o = json.loads(raw)
        chapters = [{"id": str(c["id"])[:400], "title": str(c.get("title", ""))[:200], "words": int(c["words"]),
                     "chunks": [{"s": int(s), "e": int(e), "text": str(t)[:2000], "brk": int(b)} for s, e, t, b in c["chunks"]]}
                    for c in o["chapters"]]
        if o["voice"] not in VOICES or not chapters:
            return None
        return {"id": jid, "title": str(o.get("title", "Book"))[:200], "voice": o["voice"], "at": int(o.get("at", 0)), "chapters": chapters}
    except (KeyError, TypeError, ValueError):
        return None


class Agent:
    def __init__(self, repo):
        self.gh = GitHub(repo)
        self.lock = threading.RLock()
        self.jobs, self.shas, self.paused = {}, {}, set()
        self.now = {}                    # {"job", "ch", "frac", "left"} while working
        self.hold = ""                   # why nothing runs although there is work
        self.dirty, self.pushed = True, 0
        self.etag = None
        os.makedirs(WORK, exist_ok=True)
        # {"done": {job: {chapter id: {...}}}, "speed": {voice: x}, "errors": {job: {"text", "at"}}}
        self.state = {"done": {}, "speed": {}, "errors": {}, **(narrate.read_json(os.path.join(WORK, "state.json")) or {})}

    def save(self):
        tmp = os.path.join(WORK, "state.json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh)
        os.replace(tmp, os.path.join(WORK, "state.json"))

    # -- what the phone asks for
    def pull(self):
        code, files, etag = self.gh.call("GET", "/contents/voice?ref=main", etag=self.etag)
        if code == 304:
            return
        files = files if isinstance(files, list) else []
        found, paused, retry = {}, self.paused, {}
        for f in files:
            m = JOB_FILE.match(f["name"])
            if m:
                jid = m.group(1)
                if self.shas.get(jid) == f["sha"]:
                    found[jid] = self.jobs.get(jid)
                    continue
                self.shas[jid] = f["sha"]
                found[jid] = clean_job(jid, self.gh.text(f["sha"]))
                log("asked for:", found[jid]["title"] if found[jid] else f"{f['name']} (not readable, ignored)")
            elif f["name"] == "control.json":
                try:
                    o = json.loads(self.gh.text(f["sha"]))
                    paused, retry = set(o.get("paused", [])), dict(o.get("retry", {}))
                except (ValueError, AttributeError, TypeError):
                    pass
        with self.lock:
            for jid in set(self.jobs) - set(found):
                log("removed:", jid)
            for jid in (set(self.state["done"]) | set(self.state["errors"])) - set(found):
                self.state["done"].pop(jid, None)
                self.state["errors"].pop(jid, None)
                shutil.rmtree(os.path.join(WORK, jid), ignore_errors=True)
            for jid, at in retry.items():
                if jid in self.state["errors"] and at > self.state["errors"][jid]["at"]:
                    self.state["errors"].pop(jid)
            self.jobs = {j: v for j, v in found.items() if v}
            self.paused, self.etag, self.dirty = paused, etag, True
            self.save()

    def forward_links(self):
        """Links the shortcut left in iCloud -> articles/in-<stamp>.txt, then off iCloud."""
        for name in sorted(os.listdir(SHARED)) if os.path.isdir(SHARED) else []:
            m = re.fullmatch(r"(\d{8}-\d{6})\.txt", name)      # not key.txt, not iCloud's placeholders
            path = os.path.join(SHARED, name)
            if not m or os.path.getsize(path) > 500_000:
                continue
            with open(path, "rb") as fh:
                data = fh.read()
            if not data.strip():
                if time.time() - os.path.getmtime(path) > 600:
                    os.unlink(path)
                continue                                        # iCloud can show the name before the text
            try:
                self.gh.call("PUT", f"/contents/articles/in-{m.group(1)}.txt", {"message": "article", "content": base64.b64encode(data).decode()})
                log("forwarded a saved link")
            except urllib.error.HTTPError as e:
                if e.code != 422:                               # 422: the phone had sent it already
                    raise
            os.unlink(path)

    # -- what the phone sees
    def status(self):
        with self.lock:
            jobs = {}
            for jid, j in self.jobs.items():
                done = self.state["done"].get(jid, {})
                left = [c for c in j["chapters"] if c["id"] not in done]
                on = self.now if self.now.get("job") == jid else {}
                state = "done" if not left else "paused" if jid in self.paused else "error" if jid in self.state["errors"] else "working" if on else "waiting"
                chars = sum(len(k["text"]) for c in left for k in c["chunks"])
                secs = chars / 15.0                                   # about 15 characters a second of speech
                if on:
                    secs -= on["frac"] * sum(len(k["text"]) for c in left if c["id"] == on["ch"] for k in c["chunks"]) / 15.0
                jobs[jid] = {"state": state, "title": j["title"], "voice": j["voice"], "n": len(j["chapters"]), "done": done,
                             "left": round(max(0, secs) / self.speed(j["voice"])),
                             **({"ch": on["ch"], "frac": round(on["frac"], 3)} if on else {}),
                             **({"error": self.state["errors"][jid]["text"]} if jid in self.state["errors"] else {})}
            return {"v": 1, "seen": int(time.time() * 1000), "hold": self.hold, "jobs": jobs,
                    "voices": [{"id": k, "label": v["label"], "about": v["about"], "speed": round(self.speed(k), 2)} for k, v in VOICES.items()]}

    def speed(self, voice):
        return self.state["speed"].get(voice) or VOICES[voice]["speed"]

    def push(self):
        st = self.status()
        entries = [("status.json", self.gh.blob(json.dumps(st).encode()))]
        for jid, j in st["jobs"].items():
            for k, d in enumerate(j["done"].values()):
                entries += [(f"audio/{jid}/{k}.m4a", d["a"]), (f"audio/{jid}/{k}.json", d["m"])]
        self.gh.replace_branch("mac", entries)
        self.pushed = time.time()

    def link(self):
        """Its own thread: the phone is answered while a line is being spoken."""
        wait = POLL
        while True:
            try:
                self.pull()
                self.forward_links()
                age = time.time() - self.pushed
                if (self.dirty and age > PUSH_EVERY) or age > HEARTBEAT:
                    self.dirty = False
                    self.push()
                wait = POLL
            except Exception as e:
                self.dirty = True
                wait = min(120, wait * 2)
                log(f"GitHub: {type(e).__name__}: {str(e)[:160]} (again in {wait} s)")
            time.sleep(wait)

    # -- making audio
    def blocked(self):
        out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout
        m = re.search(r"(\d+)%", out)
        if "Battery Power" in out and m and int(m.group(1)) < LOW_BATTERY:
            return f"The Mac's battery is at {m.group(1)}%. It goes on when it is charging"
        return ""

    def next_work(self):
        with self.lock:
            for jid, j in sorted(self.jobs.items(), key=lambda x: x[1]["at"]):
                if jid in self.paused or jid in self.state["errors"]:
                    continue
                for c in j["chapters"]:
                    if c["id"] not in self.state["done"].get(jid, {}):
                        return j, c
        return None, None

    def wanted(self, jid):
        return jid in self.jobs and jid not in self.paused

    def chapter(self, eng, job, ch):
        """Speak one chapter. -> False when it was paused or removed part-way (the lines so far are kept)."""
        import numpy as np
        n = next(i for i, c in enumerate(job["chapters"]) if c["id"] == ch["id"])
        d = os.path.join(WORK, job["id"], str(n))
        os.makedirs(d, exist_ok=True)
        line = lambda i: os.path.join(d, f"{i}.npy")
        todo = [i for i, c in enumerate(ch["chunks"]) if c["text"].strip()]
        size = sum(len(ch["chunks"][i]["text"]) for i in todo) or 1
        have = sum(len(ch["chunks"][i]["text"]) for i in todo if os.path.exists(line(i)))
        left = [i for i in todo if not os.path.exists(line(i))]
        with self.lock:
            self.now = {"job": job["id"], "ch": ch["id"], "frac": have / size}
            self.dirty = True
        work = made = 0.0
        while left:
            if not self.wanted(job["id"]) or self.blocked():
                return False
            group, left = left[:eng.group], left[eng.group:]
            t = time.time()
            for i, a in zip(group, eng.speak([ch["chunks"][i]["text"] for i in group])):
                with open(line(i) + ".tmp", "wb") as fh:
                    np.save(fh, narrate.trim(a, eng.sr) if len(a) else a)
                os.replace(line(i) + ".tmp", line(i))
                made += len(a) / eng.sr
                have += len(ch["chunks"][i]["text"])
            work += time.time() - t
            with self.lock:
                self.now["frac"] = have / size
                self.dirty = True
                if made > 20:
                    self.state["speed"][job["voice"]] = round(made / work, 2)
        # a chunk with nothing to say was never spoken and is not in the map
        spoken = {**ch, "chunks": [c if c["text"].strip() else {**c, "text": ""} for c in ch["chunks"]]}
        m4a, tmap = os.path.join(d, "out.m4a"), os.path.join(d, "out.json")
        dur = narrate.finish_chapter(eng, spoken, {i: np.load(line(i)) for i in todo}, m4a, tmap)
        with open(m4a, "rb") as fa, open(tmap, "rb") as fm:
            audio, times = fa.read(), fm.read()
        entry = {"a": self.gh.blob(audio), "m": self.gh.blob(times), "d": round(dur, 1), "b": len(audio), "l": VOICES[job["voice"]]["label"]}
        with self.lock:
            if job["id"] in self.jobs:
                self.state["done"].setdefault(job["id"], {})[ch["id"]] = entry
                self.save()
            self.now, self.dirty, self.pushed = {}, True, 0
        shutil.rmtree(d, ignore_errors=True)
        log(f"done: {ch['title']} — {dur/60:.1f} min of audio in {work/60:.1f} min")
        return True

    def run(self):
        threading.Thread(target=self.link, daemon=True).start()
        eng, voice, awake, idle = None, None, None, time.time()
        while True:
            job, ch = self.next_work()
            hold = self.blocked() if job else ""
            if hold != self.hold:
                self.hold, self.dirty = hold, True
            if not job or hold:
                if awake:
                    awake.kill()
                    awake = None
                if eng and time.time() - idle > 120:      # give the memory back
                    eng.close()
                    eng = voice = None
                time.sleep(2)
                continue
            if not awake:       # the Mac doesn't doze off in the middle of a book (closing the lid still works)
                awake = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
            try:
                if voice != job["voice"]:
                    if eng:
                        eng.close()
                    eng = voice = None
                    log("loading", job["voice"])
                    with self.lock:
                        self.now, self.dirty = {"job": job["id"], "ch": ch["id"], "frac": 0}, True
                    eng, voice = engine(job["voice"]), job["voice"]
                tries = 0
                while True:
                    try:
                        self.chapter(eng, job, ch)
                        break
                    except urllib.error.URLError as e:     # offline: the lines are kept, only the upload is due
                        tries += 1
                        log("upload:", e)
                        if tries > 20:
                            raise
                        time.sleep(min(300, 10 * tries))
            except Exception as e:
                traceback.print_exc()
                with self.lock:
                    self.state["errors"][job["id"]] = {"text": f"{type(e).__name__}: {str(e)[:160]}", "at": int(time.time() * 1000)}
                    self.save()
                if eng:
                    eng.close()
                eng = voice = None
            with self.lock:
                self.now, self.dirty = {}, True
            idle = time.time()


# ---------------------------------------------------------------- setup

def gh(*a):
    return subprocess.run(["gh", *a], capture_output=True, text=True)


def setup(repo):
    if not repo:
        repo = gh("api", "user", "-q", ".login").stdout.strip() + "/reader-sync"
    r = gh("api", f"repos/{repo}", "-q", ".private")
    if r.returncode:
        r = gh("repo", "create", repo, "--private", "--add-readme", "--description", "Reading position and audiobooks, private")
        if r.returncode:
            sys.exit(r.stderr.strip())
        print("made the private repo", repo)
    elif r.stdout.strip() != "true":
        sys.exit(f"{repo} is public: your books' text would be too. Use a private repo.")
    with open(CONFIG, "w", encoding="utf-8") as fh:
        json.dump({"repo": repo}, fh)
    with open(PLIST, "wb") as fh:
        plistlib.dump({"Label": LABEL, "ProgramArguments": [sys.executable, os.path.join(HERE, "agent.py")],
                       "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 60, "Nice": 5,
                       "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONUNBUFFERED": "1"},
                       "StandardOutPath": os.path.expanduser("~/Library/Logs/library-narrator.log"),
                       "StandardErrorPath": os.path.expanduser("~/Library/Logs/library-narrator.log")}, fh)
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    time.sleep(1)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", PLIST], capture_output=True, text=True)
    print("running, and at every login. Log: ~/Library/Logs/library-narrator.log" if not r.returncode else "launchctl: " + r.stderr.strip())


def stop():
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    if os.path.exists(PLIST):
        os.unlink(PLIST)
    print("stopped")


if __name__ == "__main__":
    a = sys.argv[1:]
    if "-h" in a or "--help" in a:
        print(__doc__)
    elif "--setup" in a:
        setup(next((x for x in a if "/" in x), ""))
    elif "--stop" in a:
        stop()
    else:
        repo = (narrate.read_json(CONFIG) or {}).get("repo")
        if not repo:
            sys.exit("Run it once with --setup")
        log("narrator for", repo)
        Agent(repo).run()
