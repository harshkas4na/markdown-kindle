#!/usr/bin/env node
/* Drives the built reader in headless Chrome and checks the things that have
   broken before. Needs Chrome and `npm install` in tools/podcast.

     python3 tools/build-reader.py && node tools/test-reader.mjs [group …]

   Nothing leaves this machine: GitHub is faked in-page for the sync and
   archive checks, and every run uses a throwaway browser profile. */
import { spawn } from "node:child_process";
import { AsyncLocalStorage } from "node:async_hooks";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium, webkit } from "./podcast/node_modules/playwright-core/index.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const PORT = +process.env.PORT || 8123, BASE = `http://127.0.0.1:${PORT}/`;
let failed = 0, passed = 0;
// groups run at the same time; each one's lines are kept together
const group = new AsyncLocalStorage(), log = t => group.getStore().push(t);
const check = (ok, what, extra) => { ok ? passed++ : failed++; log(`${ok ? "  ok  " : "  FAIL"} ${what}${ok || extra === undefined ? "" : "  → " + JSON.stringify(extra)}`); };
const section = t => log("\n" + t);

const srv = spawn("python3", ["-c", `import http.server;from devserver import ReaderHandler as H;http.server.ThreadingHTTPServer(("127.0.0.1",${PORT}),H).serve_forever()`],
  { cwd: path.join(ROOT, "tools"), stdio: "ignore" });
for (let i = 0; i < 50; i++) { try { await fetch(BASE + "sw.js"); break; } catch { await new Promise(r => setTimeout(r, 100)); } }

const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--autoplay-policy=no-user-gesture-required"] });
const errors = [];
/* a fresh device, already unlocked */
async function device(opts = {}) {
  const ctx = await (opts.browser || browser).newContext({ viewport: opts.viewport || { width: 1000, height: 800 }, serviceWorkers: opts.sw ? "allow" : "block" });
  if (!opts.locked) await ctx.addInitScript(() => localStorage.setItem("hkr.unlocked", "1"));
  await ctx.addInitScript(() => { window.confirm = window.alert = () => { throw new Error("dialog"); }; });
  const page = await ctx.newPage();
  page.on("pageerror", e => { errors.push(e.message + " | " + String(e.stack).split("\n").slice(1, 3).join(" ")); });
  await page.goto(BASE + (opts.hash || ""));
  await page.waitForFunction(() => typeof booted !== "undefined" && (booted || !document.getElementById("locked").classList.contains("hidden")));
  return page;
}
const open = async (page, id, wait = 350) => { await page.evaluate(id => nav("#c/" + encodeURIComponent(id)), id); await page.waitForFunction(id => cur >= 0 && CHAPTERS[cur].id === id, id); await page.waitForTimeout(wait); };

const groups = {
async reading() {
  const p = await device();
  // a book of our own: known text, known lengths
  await p.evaluate(async () => {
    const para = n => Array.from({ length: n }, (_, i) => `Sentence number ${i} talks about liquidity and pools.`).join(" ");
    await importFiles([new File([`# Tiny one\n\nJust a line.\n\n# Tiny two\n\nAnother line.\n\n# Listy\n\n- alpha item\n- beta item\n\nThe word liquidity and again liquidity here.\n\n| a | b |\n|---|---|\n| one | two |\n\n# Long\n\n${Array.from({ length: 30 }, () => para(6)).join("\n\n")}\n\nThe purple walrus & friends sing loudly.\n\n| head | cell |\n|---|---|\n| purple | table words |\n`], "Test Book.md")]);
  });
  const T = await p.evaluate(() => Object.values(BOOKS).find(b => b.title === "Test Book").chapters.map(i => CHAPTERS[i].id));

  section("Progress");
  await open(p, T[0]);
  check(await p.evaluate(() => pageCount === 1), "the tiny chapter is one page");
  await p.evaluate(() => next()); await p.waitForTimeout(700);
  check(await p.evaluate(id => chPct(id) === 1 && CHAPTERS[cur].title === "Tiny two", T[0]), "a one-page chapter is finished by going on to the next", await p.evaluate(id => progress[id], T[0]));
  await open(p, T[0]);
  check(await p.evaluate(id => chPct(id) === 1, T[0]), "…and stays finished when opened again");
  await open(p, T[3]);
  await p.evaluate(() => { goTo(3); goTo(5); goTo(2); }); await p.waitForTimeout(350);
  const st = await p.evaluate(id => ({ far: chPct(id), pct: progress[id].pct, want: 5 / (pageCount - 1), at: 2 / (pageCount - 1), words: stats.days[todayKey()] }), T[3]);
  check(Math.abs(st.far - st.want) < 1e-6 && Math.abs(st.pct - st.at) < 1e-6, "paging back keeps the furthest point", st);
  await p.evaluate(() => { goTo(5); goTo(2); });
  check(await p.evaluate(w => stats.days[todayKey()] === w, st.words), "re-reading doesn't count the same words twice");
  await p.evaluate(() => nav("")); await p.waitForTimeout(500); await open(p, T[3]);
  check(await p.evaluate(() => page === 2), "reopening returns to the page");
  const t0 = await p.evaluate(id => progress[id].t, T[3]);
  await p.evaluate(() => reflowKeepingPct(() => { S.fs = 22; applySettings(); })); await p.waitForTimeout(500);
  check(await p.evaluate(([id, t]) => progress[id].t === t, [T[3], t0]), "a font change is not a new reading position");

  section("Pages");
  await p.evaluate(() => { S.mode = "scroll"; applySettings(); }); await open(p, T[1]); await open(p, T[3]);
  await p.keyboard.press("End"); await p.waitForTimeout(400);
  check(await p.evaluate(() => curPct() > .98 && +$("slider").value > 95), "scroll mode: End and the slider work");
  await p.evaluate(() => { S.mode = "page"; applySettings(); });

  section("Search");
  const found = await p.evaluate(async () => {
    nav("#search"); await new Promise(r => setTimeout(r, 400));
    const i = $("pageSearchBox"); i.value = "purple walrus"; i.dispatchEvent(new Event("input")); await new Promise(r => setTimeout(r, 1500));
    const n = document.querySelectorAll(".sres").length, html = document.querySelector(".sres").innerHTML;
    document.querySelector(".sres").click(); await new Promise(r => setTimeout(r, 900));
    const m = content.querySelector("mark.found"); const q = m && m.getBoundingClientRect(), v = pages.getBoundingClientRect();
    return { n, html, text: m && m.textContent, visible: !!q && q.left >= v.left && q.right <= v.right, page };
  });
  check(found.text && /purple/.test(found.text) && found.visible && found.page > 0, "a result opens at the passage", found);
  check(await p.evaluate(() => { const r = searchChapters("amp"); return !/&<mark>/.test(searchResultsHtml("amp", { ...r, results: [{ c: CHAPTERS[0], snip: "R&D amp", score: 1, at: 0 }] })); }), "matches are not marked inside &amp;");
  await p.goBack(); await p.waitForTimeout(500);
  check(await p.evaluate(() => $("pageSearchBox").value === "purple walrus" && !!document.querySelector(".sres")), "going back keeps the results");

  section("Highlights");
  await open(p, T[2]);
  const hl = await p.evaluate(() => {
    const el = [...content.querySelectorAll("p")].find(x => /again liquidity/.test(x.textContent)), n = el.firstChild, k = n.nodeValue.lastIndexOf("liquidity");
    const sel = getSelection(), r = document.createRange(); r.setStart(n, k); r.setEnd(n, k + 9); sel.removeAllRanges(); sel.addRange(r);
    highlightSelection(false);
    const m = content.querySelector("mark.hl"), before = m.previousSibling.nodeValue;
    const li = content.querySelectorAll("li"), r2 = document.createRange(); r2.setStart(li[0].firstChild, 0); r2.setEnd(li[1].firstChild, 4); sel.removeAllRanges(); sel.addRange(r2);
    highlightSelection(false);
    return { before, n: content.querySelectorAll("mark.hl").length, li: [...content.querySelectorAll("li mark")].map(x => x.textContent) };
  });
  check(/again $/.test(hl.before), "the second occurrence is marked, not the first", hl);
  check(hl.li.join("|") === "alpha item|beta", "a selection across list items is drawn", hl);
  await open(p, T[1]); await open(p, T[2]);
  check(await p.evaluate(() => /again $/.test(content.querySelector('mark.hl[data-hl="0"]').previousSibling.nodeValue) && content.querySelectorAll("li mark").length === 2), "both survive reopening");

  check(await p.evaluate(() => ttsSpokenWord("constructor") === "constructor" && ttsSpokenWord("UHI,") === "U H I,"), "\"constructor\" is spoken as a word");
  await open(p, T[3]);
  const tbl = await p.evaluate(async () => {
    S.ttsVoice = ""; ttsBuildWords(); const i = ttsT.texts.lastIndexOf("words"); goTo(pageCount - 1, false); ttsSetWord(i); await new Promise(r => setTimeout(r, 400));
    return { page, pageCount, td: !!ttsWords[i].closest("td") };
  });
  check(tbl.td && tbl.page >= tbl.pageCount - 2, "reading a table stays on its page", tbl);
  await p.context().close();
},
async columns() {
  section("Two columns");
  const wide = await device({ viewport: { width: 1400, height: 800 } });
  const cols = await wide.evaluate(async () => {
    S.cols = "2"; S.mode = "page"; applySettings(); const out = [];
    for (const c of CHAPTERS.filter(c => c.words > 300 && c.words < 1500).slice(0, 12)) {
      nav("#c/" + encodeURIComponent(c.id));
      while (cur !== c.idx) await new Promise(r => setTimeout(r, 30));
      await new Promise(r => setTimeout(r, 450));
      const lastEl = [...content.querySelectorAll("*")].pop(); goTo(pageCount - 1, false); await new Promise(r => setTimeout(r, 30));
      const q = lastEl.getBoundingClientRect(), v = pages.getBoundingClientRect();
      out.push(q.left >= v.left - 2 && q.right <= v.right + 2);
    } return out;
  });
  check(cols.every(Boolean), "two columns: the last page always shows the end of the chapter", cols);
  await wide.context().close();
},
async listen() {
  section("Listen");
  const p = await device();
  const nar = await p.evaluate(() => { const b = Object.values(BOOKS).find(b => b.chapters.filter(i => NARRATED[CHAPTERS[i].id]).length > 2); return b && CHAPTERS[b.chapters.find((i, k) => NARRATED[CHAPTERS[i].id] && NARRATED[(CHAPTERS[b.chapters[k + 1]] || {}).id])].id; });
  if (nar) {
    const sync = await p.evaluate(async () => {
      const bad = []; S.ttsVoice = "studio";
      for (const c of CHAPTERS) if (NARRATED[c.id]) {
        const d = document.createElement("div"); d.innerHTML = mdToHtml(c.md);
        const m = await (await fetch(NARRATED[c.id].m)).json(); if (m.words !== ttsTokenize(d, false).texts.length) bad.push(c.id);
      } return bad;
    });
    check(!sync.length, "every studio timing map matches the words on the page", sync);
    // lock the phone: no animation frames, page hidden — the next chapter must still start
    await open(p, nar);
    await p.evaluate(async () => {
      S.ttsVoice = "studio"; ui.studioIntro = true; ttsOpen(true);
      Object.defineProperty(document, "visibilityState", { get: () => window._hidden ? "hidden" : "visible", configurable: true });
    });
    await p.waitForFunction(() => { const a = $("ttsAudio"); return a.dataset.kind === "studio" && a.currentTime > .3; }, null, { timeout: 20000 });
    const from = await p.evaluate(() => { window._hidden = true; window.requestAnimationFrame = () => 0; const a = $("ttsAudio"); a.currentTime = a.duration - .6; return cur; });
    const went = await p.waitForFunction(f => { const a = $("ttsAudio"); return cur !== f && a.dataset.kind === "studio" && !a.paused && a.currentTime > .3; }, from, { timeout: 15000, polling: 200 }).then(() => true, () => false);
    check(went, "with the screen off, the next chapter starts by itself", await p.evaluate(() => ({ cur, kind: $("ttsAudio").dataset.kind, sp: ttsSpeaking })));
    await p.evaluate(() => { ttsSleepMin = -1; const a = $("ttsAudio"); a.currentTime = a.duration - .5; });
    await p.waitForTimeout(2500);
    check(await p.evaluate(f => !ttsSpeaking && cur === f + 1 && ttsSleepMin === 0, from), "sleep timer stops at the end of the chapter");
  }
  await p.context().close();
},
async lock() {
  section("Site lock");
  const L = await device({ locked: true, hash: "#s/b/nothing-like-this" });
  if (await L.evaluate(() => !!ACCESS_HASH)) {
    const locked = () => L.evaluate(() => !$("locked").classList.contains("hidden"));
    check(await locked(), "an invented share link shows the lock screen");
    for (const h of ["#s/b/constructor", "#s/c/x", "#%E0%A4%A"]) { await L.evaluate(h => { location.hash = h; }, h); await L.waitForTimeout(200); check(await locked(), `${h} stays locked`); }
    await L.evaluate(() => { location.hash = "#s/b/" + encodeURIComponent(Object.keys(BOOKS)[0]); }); await L.waitForTimeout(500);
    check(!await locked(), "a real share link opens");
  } else log("  (site lock is off in this build)");
  await L.context().close();
},
async sync() {
  section("Sync between two devices");
  const repo = { file: null, sha: 0, puts: 0, private: true, conflict: 0 };
  const fakeGitHub = async page => page.route("https://api.github.com/**", async route => {
    const q = route.request(), u = new URL(q.url()), cors = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "*" };
    const send = (status, body) => route.fulfill({ status, headers: cors, contentType: "application/json", body: JSON.stringify(body) });
    if (q.method() === "OPTIONS") return send(200, {});
    if (u.pathname === "/repos/me/notes") return send(200, { private: repo.private });
    if (q.method() === "GET") return repo.file ? send(200, { sha: String(repo.sha), content: repo.file.replace(/(.{60})/g, "$1\n") }) : send(404, { message: "Not Found" });
    const b = JSON.parse(q.postData());
    if (repo.conflict-- > 0 || (repo.file ? b.sha !== String(repo.sha) : b.sha)) return send(409, { message: "conflict" });
    repo.file = b.content; repo.sha++; repo.puts++; return send(200, {});
  });
  const A = await device(), B = await device(); await fakeGitHub(A); await fakeGitHub(B);
  const connect = async page => {
    await page.evaluate(() => { syncSetup(); }); await page.fill("#sheetIn", "me/notes"); await page.click('#sheet [data-act="ok"]');
    await page.waitForTimeout(100); await page.fill("#sheetIn", "tok"); await page.click('#sheet [data-act="ok"]'); await page.waitForTimeout(600);
  };
  repo.private = false; await connect(A);
  check(await A.evaluate(() => !syncOn()), "a public repo is refused"); repo.private = true;
  const id = await A.evaluate(() => CHAPTERS.find(c => c.words > 2500 && c.words < 5000).id);
  await A.evaluate(id => { highlights[id] = [{ text: "from A “quoted” ünï", t: 1 }, { text: "will be deleted", t: 2 }]; store.set("highlights", highlights); stats.days = { "2026-01-01": 100 }; store.set("stats", stats); ttsDict.uniswap = "you nee"; }, id);
  await B.evaluate(id => { highlights[id] = [{ text: "from B", t: 3 }]; store.set("highlights", highlights); stats.days = { "2026-01-01": 50 }; store.set("stats", stats); }, id);
  await connect(A); await connect(B); const run = page => page.evaluate(() => syncRun());
  await run(A);
  const texts = page => page.evaluate(id => (highlights[id] || []).map(h => h.text + (h.note ? "+" + h.note : "")).sort().join("|"), id);
  check(await texts(A) === await texts(B) && (await texts(A)).split("|").length === 3, "both have all highlights", [await texts(A), await texts(B)]);
  check(await B.evaluate(() => dayTotals("d")["2026-01-01"] === 150 && ttsDict.uniswap === "you nee"), "reading time adds up over devices");
  await run(B); await run(A); await run(B);
  check(await A.evaluate(() => dayTotals("d")["2026-01-01"] === 150), "…and doesn't grow by syncing again");
  const puts = repo.puts; await run(A); await run(B); check(repo.puts === puts, "nothing changed, nothing written");
  await A.evaluate(id => { removeHighlight(id, highlights[id].findIndex(h => h.t === 2)); }, id);
  await B.evaluate(id => { const h = highlights[id].find(h => h.t === 1); h.note = "note"; h.u = Date.now(); store.set("highlights", highlights); }, id);
  await run(A); repo.conflict = 1; await run(B); await run(A);
  check(await texts(A) === "from A “quoted” ünï+note|from B" && await texts(B) === await texts(A), "a deletion and an edit both arrive, through a write conflict", [await texts(A), await texts(B)]);
  await open(A, id); await A.evaluate(() => goTo(4)); await A.waitForTimeout(400); await run(A);
  await open(B, id); await run(B); await B.waitForTimeout(300);
  const jump = await B.evaluate(() => $("toast") && $("toast").textContent);
  await B.evaluate(() => $("toast").querySelector(".go").click()); await B.waitForTimeout(500);
  check(/other device/.test(jump) && await B.evaluate(() => page === 4), "the other device offers the page you were on", jump);
  repo.file = null; repo.sha = 0; await run(A);
  check((await texts(A)).split("|").length === 2 && repo.file, "a deleted sync file never deletes your data");
  check(await A.evaluate(() => { SY.base = {}; const d = {}; DATA_KEYS.forEach(k => d[k] = store.get(k, null)); return !JSON.stringify(d).includes("tok\"") && !DATA_KEYS.includes("sync"); }), "the token is not in backups");

  section("Archive from the phone");
  const calls = [];
  await A.unroute("https://api.github.com/**");
  await A.route("https://api.github.com/**", async route => {
    const q = route.request(), u = new URL(q.url()).pathname; const h = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "*" };
    if (q.method() !== "OPTIONS") calls.push([q.method(), u, q.postData()]);
    const known = /\/git\/(ref\/heads\/main|commits\/?.*|trees\/?.*)$/.test(u) && q.method() !== "PATCH" || (q.method() === "PATCH" && /\/git\/refs\/heads\/main$/.test(u)) || q.method() === "OPTIONS";
    return route.fulfill({ status: known ? 200 : 404, headers: h, contentType: "application/json", body: JSON.stringify({ sha: "s", object: { sha: "h" }, tree: q.method() === "GET" && /trees/.test(u) ? [{ path: "library/x/y/1.md", type: "blob", mode: "100644", sha: "b" }] : { sha: "t" } }) });
  });
  const arch = await A.evaluate(async () => { ghKey = "k"; ui.ghRepo = "me/lib"; try { return await ghRemoveBook({ id: "x/y", title: "Y" }, true); } catch (e) { return e.message; } });
  check(arch === true, "the commit is made with GitHub's real endpoints", arch);
  check(!/claude|co-authored/i.test((calls.find(c => c[1].endsWith("/git/commits")) || [])[2] || ""), "its message is only the message");
  await A.context().close(); await B.context().close();
},
async voice() {
  section("Live voice");
  // Safari's engine too, when Playwright has it (node tools/podcast/node_modules/playwright-core/cli.js install webkit):
  // the last voice worked in Chrome and could never start on an iPhone
  const safari = fs.existsSync(webkit.executablePath()) ? await webkit.launch() : null;
  if (!safari) log("  (Safari's engine is not installed: Chrome only)");
  const listen = async (name, b) => {
    const p = await device({ sw: true, browser: b });
    await p.evaluate(() => navigator.serviceWorker.ready); await p.waitForTimeout(1500);
    await p.reload(); await p.waitForFunction(() => booted);
    const outside = []; p.context().on("request", r => { if (!r.url().startsWith(BASE) && /^http/.test(r.url())) outside.push(r.url()); });
    const id = await p.evaluate(() => CHAPTERS.find(c => !NARRATED[c.id] && c.words > 600).id); await open(p, id, 600);
    // a real tap: Safari starts sound only from one
    await p.evaluate(() => { const b = document.createElement("button"); b.id = "tapme"; b.style.cssText = "position:fixed;inset:0 auto auto 0;width:80px;height:80px;z-index:99999"; b.onclick = () => { b.remove(); ttsOpen(true); }; document.body.append(b); });
    await p.click("#tapme");
    const ok = await p.waitForFunction(() => liveFailed || ($("ttsAudio").dataset.kind === "speech" && ttsIdx > 8), null, { timeout: 45000, polling: 200 }).then(() => true, () => false);
    const st = await p.evaluate(() => ({ isolated: crossOriginIsolated, failed: liveFailed, word: ttsIdx, work: +kRtf.toFixed(2), toast: $("toast") && $("toast").textContent }));
    check(ok && !st.failed && st.word > 8, `${name}: downloads, speaks and moves through the text`, st);
    check(st.isolated && st.work < 1, `${name}: faster than speech (${st.work} s of work per second)`, st);
    check(!outside.length, `${name}: nothing is fetched from another site`, outside.slice(0, 3));
    await p.context().close();
  };
  await listen("Chrome", browser);
  if (safari) { await listen("Safari's engine", safari); await safari.close(); }
},
async back() {
  section("Back and home");
  const at = page => page.evaluate(() => !home.classList.contains("hidden") ? "home" : !reader.classList.contains("hidden") ? "reader" : "book");
  const tap = async (page, sel) => { await page.evaluate(sel => { showBars(); document.querySelector(sel).click(); }, sel); await page.waitForTimeout(700); return at(page); };
  // straight into a chapter, the way the home-screen app opens
  const first = await device(), id = await first.evaluate(() => CHAPTERS.find(c => c.words > 800).id); await first.context().close();
  const p = await device({ hash: "#c/" + encodeURIComponent(id) }); await p.waitForTimeout(500);
  check(await at(p) === "reader", "opens on the chapter");
  check(await tap(p, "#btnToc") === "book", "‹ goes to its book"); check(await tap(p, "#tocBack") === "home", "‹ again goes home, not back to the chapter");
  await open(p, id); check(await tap(p, "#btnHome") === "home", "the house button goes home in one tap");
  // the phone's own back button
  const q = await device({ hash: "#c/" + encodeURIComponent(id) }); await q.waitForTimeout(500);
  await q.evaluate(() => history.back()); await q.waitForTimeout(500); const one = await at(q);
  await q.evaluate(() => history.back()); await q.waitForTimeout(500);
  check(one === "book" && await at(q) === "home", "the phone's back button: chapter, book, home", [one, await at(q)]);
  // deep: book → chapter → book overview → other tabs
  await q.evaluate(id => nav(bookHash(BOOKS[chapterById(id).book])), id); await q.waitForTimeout(500); await open(q, id);
  await q.reload(); await q.waitForFunction(() => booted && cur >= 0); await q.waitForTimeout(400);
  check(await tap(q, "#btnToc") === "book" && await tap(q, "#tocBack") === "home", "still right after a reload");
  const len = await q.evaluate(async () => { const w = ms => new Promise(r => setTimeout(r, ms)), a = history.length;
    for (let i = 0; i < 4; i++) { nav(bookHash(Object.values(BOOKS)[i])); await w(350); goHome(); await w(350); } return history.length - a; });
  check(len <= 1, "going home doesn't pile up history", len);
  await p.context().close(); await q.context().close();
},
async update() {
  section("New versions");
  const p = await device(), page = await p.evaluate(async () => (await fetch("index.html")).text()), id = await p.evaluate(() => BUILD_ID);
  let build = "aaaaaaaaaa";
  await p.route("**/version.json*", r => r.fulfill({ contentType: "application/json", body: JSON.stringify({ build }) }));
  await p.route(u => u.pathname === "/index.html" || u.pathname === "/", r => r.fulfill({ contentType: "text/html", body: page.replaceAll(id, build) }));
  await p.evaluate(() => { updChecked = 0; shownAt = Date.now(); document.dispatchEvent(new Event("visibilitychange")); });
  check(await p.waitForFunction(b => typeof BUILD_ID !== "undefined" && BUILD_ID === b, build, { timeout: 15000 }).then(() => true, () => false), "an untouched page updates itself when it comes back into view");
  await p.waitForFunction(() => booted); await p.waitForTimeout(800); build = "bbbbbbbbbb";
  await p.mouse.move(5, 5); await p.keyboard.press("Shift");
  await p.evaluate(() => { shownAt = 0; checkUpdate(true); }); await p.waitForTimeout(2500);
  check(await p.evaluate(() => BUILD_ID === "aaaaaaaaaa" && /new version/i.test($("toast").textContent) && /tap to update/.test($("updateBar").textContent)), "one in use is told, not interrupted");
  await p.click("#updateBar button"); check(await p.waitForFunction(() => typeof BUILD_ID !== "undefined" && BUILD_ID === "bbbbbbbbbb", null, { timeout: 15000 }).then(() => true, () => false), "tapping it updates");
  await p.context().close();
},
async articles() {
  section("Articles");
  const files = new Map(), cors = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "*" }; let rev = 0, reads = [];
  const put = (name, text) => files.set(name, { sha: "s" + ++rev, text });
  const words = (w, n) => Array.from({ length: n }, (_, i) => `${w} sentence number ${i} says something useful.`).join(" ");
  const who = { name: "Ada_L", screen_name: "ada" }, post = (id, text, x = {}) => ({ type: "status", id, text, url: `https://x.com/ada/status/${id}`, author: who, media: {}, ...x });
  const X = {
    "1111111111": { status: post("1111111111", "", { article: { title: "The *big* idea", content: { entityMap: [{ key: "0", value: { type: "LINK", data: { url: "https://a.com/x_(y)" } } }, { key: "1", value: { type: "MEDIA", data: { caption: "A chart", mediaItems: [{ mediaId: "7" }] } } }],
      blocks: [{ type: "header-one", text: "Part one" }, { type: "unstyled", text: "Read this link and bold 2*3 text", entityRanges: [{ key: 0, offset: 10, length: 4 }], inlineStyleRanges: [{ offset: 19, length: 4, style: "Bold" }] }, { type: "atomic", text: " ", entityRanges: [{ key: 1, offset: 0, length: 1 }] }, { type: "unordered-list-item", text: "one" }, { type: "unordered-list-item", text: "two" }, { type: "unstyled", text: words("Article", 40) }] },
      media_entities: [{ media_id: "7", media_info: { original_img_url: "https://pbs.twimg.com/media/chart.jpg" } }] } }) },
    "2222222222": { status: post("2222222222", "How to think:"), thread: [post("2222222222", "How to think:"), post("2222222223", "First, slow_down.\nThen look."), post("2222222224", words("Thread", 30)), { ...post("3", "a stranger's reply"), author: { screen_name: "bob", name: "Bob" } }] },
  };
  const device2 = async () => {
    const p = await device({ viewport: { width: 390, height: 800 } });
    await p.route("https://api.fxtwitter.com/**", r => { const id = r.request().url().split("/").pop(); reads.push("x" + id); return r.fulfill({ status: X[id] ? 200 : 404, headers: cors, contentType: "application/json", body: JSON.stringify(X[id] || {}) }); });
    await p.route("https://r.jina.ai/**", r => { const u = r.request().url().slice(18); reads.push(u); return r.fulfill({ headers: cors, contentType: "application/json", body: JSON.stringify({ data: /locked/.test(u) ? { title: "Just a moment...", content: "Checking your browser" } : { title: "Good Systems | Acme Blog", content: `[Home](/) [About](/a)\n\n# Good Systems\n\n${words("Web", 50)}\n\nWe wrote**0 lines**of it.\n\n[![Image 3: pic](https://acme.dev/p.png)](https://acme.dev/p)\n\n[Next post](/n) [Subscribe](/s)`, metadata: { author: "Grace" } } }) }); });
    await p.route(/^https:\/\/(pbs\.twimg\.com|acme\.dev|wsrv\.nl)\//, r => r.fulfill({ headers: cors, contentType: "image/png", body: fs.readFileSync(path.join(ROOT, "icons/icon-192.png")) }));
    await p.route("https://api.github.com/**", r => {
      const q = r.request(), u = new URL(q.url()), f = decodeURIComponent(u.pathname).replace("/repos/me/notes/contents/", ""), send = (c, b) => r.fulfill({ status: c, headers: cors, contentType: "application/json", body: JSON.stringify(b) });
      if (q.method() === "OPTIONS") return send(200, {});
      const blob = u.pathname.match(/blobs\/(\w+)$/); if (blob) return send(200, { content: Buffer.from([...files.values()].find(x => x.sha === blob[1]).text).toString("base64") });
      if (f === "articles") return files.size ? send(200, [...files].filter(([n]) => n.startsWith("articles/")).map(([n, x]) => ({ name: n.slice(9), sha: x.sha }))) : send(404, {});
      if (q.method() === "GET") return files.has(f) ? send(200, { sha: files.get(f).sha, content: Buffer.from(files.get(f).text).toString("base64") }) : send(404, {});
      const b = JSON.parse(q.postData()), had = files.get(f);
      if (q.method() === "DELETE") { files.delete(f); return send(200, {}); }
      if (had && b.sha !== had.sha) return send(422, {}); put(f, Buffer.from(b.content, "base64").toString()); return send(200, { content: { sha: files.get(f).sha } });
    });
    await p.evaluate(() => { SY = { repo: "me/notes", key: "k", dev: "d" + Math.random(), base: {}, at: Date.now(), err: "" }; store.set("sync", SY); });
    return p;
  };
  const p = await device2(), get = (p, id) => p.evaluate(id => { const a = arts.find(a => a.id === id); return a && { ...a, pics: Object.keys(a.pics || {}).length }; }, id);
  // a link from the phone's share sheet, with tracking bits and words around it
  put("articles/in-20261225-080000.txt", "Look at this https://x.com/ada/status/1111111111?s=46&t=zz");
  await p.evaluate(() => artSync());
  const a = await get(p, "article:x1111111111");
  check(a && a.title === "The *big* idea" && a.kind === "X article" && /### ?|## Part one/.test(a.md) && a.md.includes("[link](https://a.com/x_%28y%29)") && a.md.includes("**bold**") && a.md.includes("2\\*3") && a.pics === 1, "a shared X article is read whole: headings, links, bold, pictures", a);
  check(!files.has("articles/in-20261225-080000.txt") && files.has("articles/x1111111111.json") && !/data:image/.test(files.get("articles/x1111111111.json").text), "the link is taken, the article is left for other devices", [...files.keys()]);
  check(a && new Date(a.at).getHours() === 8, "dated when it was shared, not when it was read");
  await p.evaluate(() => artAdd("https://twitter.com/ada/status/2222222222")); const t = await get(p, "article:x2222222222");
  check(t && t.title === "How to think" && t.kind === "thread of 3" && t.md.startsWith("First, slow\\_down.") && !/stranger/.test(t.md), "a thread is one article, only its author", t && [t.title, t.kind, t.md.slice(0, 60)]);
  await p.evaluate(() => artAdd("https://www.acme.dev/post/?utm_source=x&id=4#top")); const w = await p.evaluate(() => { const a = arts.find(a => a.site === "acme.dev"); return a && { ...a, pics: Object.keys(a.pics).length }; });
  check(w && w.title === "Good Systems" && w.author === "Grace" && w.url === "https://www.acme.dev/post/?id=4" && w.md.startsWith("Web sentence") && /wrote \*\*0 lines\*\*/.test(w.md) && !/Subscribe|Home/.test(w.md) && w.pics === 1, "a web page loses its menus and tracking, keeps its picture", w && { ...w, md: w.md.slice(0, 80) + "…" + w.md.slice(-120) });
  const n = reads.length; await p.evaluate(() => artAdd("acme https://acme.dev/post?id=4&utm_medium=mail")); check(await p.evaluate(() => arts.length) === 3 && reads.length === n, "the same page twice is one article");
  check(/doesn't let readers in/.test(await p.evaluate(() => artAdd("https://locked.com/a").catch(e => e.message))), "a site that refuses is left alone, and says what to do");
  // the page itself
  await p.evaluate(() => nav("#b/articles")); await p.waitForTimeout(600);
  check(await p.evaluate(() => document.querySelectorAll(".acard").length === 3 && /3 to read/.test($("artSub").textContent) && document.querySelector("#bottomNav .on").dataset.tab === "arts"), "they have their own tab");
  await p.evaluate(() => goHome()); await p.waitForTimeout(600);
  check(await p.evaluate(() => document.querySelectorAll(".acardh").length === 3 && !document.querySelector('.bookcard[data-book="articles"]')), "and a row in the library, not a book on the shelves");
  // another one arrives while this one is open
  await open(p, "article:x2222222222"); const before = await p.evaluate(() => [CHAPTERS[cur].id, document.querySelector(".art-by").textContent]);
  put("articles/in-20261225-090000.txt", "https://example.org/new"); await p.evaluate(() => artSync());
  check(await p.evaluate(id => CHAPTERS[cur].id === id && arts.length === 4 && siblingChapter(1) !== cur, before[0]) && /@ada/.test(before[1]), "a new article doesn't disturb the one being read", before);
  check(await p.evaluate(() => { ttsBuildWords(); return !ttsT.texts.includes("original") && ttsT.texts[0] === "How"; }), "the voice skips the line under the title");
  // done with it: archive, next
  const nx = await p.evaluate(() => CHAPTERS[siblingChapter(1)].id); await p.evaluate(() => { goTo(pageCount - 1, false); document.querySelector('[data-ce="done"]').click(); }); await p.waitForTimeout(900);
  check(await p.evaluate(nx => CHAPTERS[cur].id === nx && artArchived("article:x2222222222"), nx), "Archive goes on to the next one");
  // the second device
  const q = await device2(); await p.evaluate(() => syncRun()); await q.evaluate(async () => { await syncRun(); await artSync(); });
  check(await q.evaluate(() => arts.length === 4 && artArchived("article:x2222222222") && Object.keys(arts.find(a => a.id === "article:x1111111111").pics).length === 1), "the other device has them all, archive and pictures included", await q.evaluate(() => arts.map(a => a.id)));
  await q.evaluate(() => { confirmSheet = async () => true; return artDelete(arts.find(a => a.id === "article:x1111111111")); }); await p.evaluate(() => nav("#b/articles")); await p.waitForTimeout(900); await p.evaluate(() => artSync());
  check(await p.evaluate(() => arts.length === 3 && !arts.some(a => a.id === "article:x1111111111")), "deleted on one, gone on both");
  await q.evaluate(() => { location.hash = "#save=" + encodeURIComponent("https://acme.dev/other"); }); await q.waitForFunction(() => arts.some(a => a.url === "https://acme.dev/other"), null, { timeout: 8000 }).catch(() => {});
  check(await q.evaluate(() => arts.some(a => a.url === "https://acme.dev/other")), "a link from a bookmark or Android's share is saved at once");
  await p.context().close(); await q.context().close();
},
async discover() {
  section("Discover");
  const p = await device();
  // the two book sites, as they answer: the catalogue is the real one
  const page = `<html><head><meta charset="utf-8"></head><body><pre>The Project Gutenberg EBook\n*** START OF THIS PROJECT GUTENBERG EBOOK X ***</pre><h1>FRANKENSTEIN</h1><h2>CONTENTS</h2><p>Letter 1</p><h2>Letter 1</h2><p>${"You will <i>rejoice</i> to hear. ".repeat(30)}</p><h2>CHAPTER I.</h2><h3>THE WHALE</h3><p>${"It was a dreary night. ".repeat(30)}</p><h2>CHAPTER II.</h2><p>${"I slept. ".repeat(40)}</p><pre>End of the Project Gutenberg EBook of X\nLICENSE</pre></body></html>`;
  let asked = [];
  await p.route("https://raw.githubusercontent.com/**", r => { asked.push(r.request().url()); return /84-h\.htm$/.test(r.request().url()) ? r.fulfill({ headers: { "access-control-allow-origin": "*" }, contentType: "text/plain", body: page }) : r.fulfill({ status: 404, headers: { "access-control-allow-origin": "*" }, body: "" }); });
  await p.evaluate(() => nav("#find")); await p.waitForFunction(() => document.querySelectorAll(".fbook").length > 20);
  check(true, "opens with books to pick from");
  await p.fill("#findBox", "frankenstein shelley"); await p.waitForFunction(() => /books?$/.test(($("findOut").querySelector(".snone") || {}).textContent || ""), null, { timeout: 20000 });
  const src = await p.evaluate(() => [...document.querySelectorAll(".fget")].map(b => b.dataset.src));
  check(src.includes("pg:84") && src.length > 1, "finds a book among 60,000 by title and author", src);
  await p.click('.fget[data-src="pg:84"]'); await p.waitForFunction(() => document.querySelector('.fget[data-src="pg:84"]').textContent === "Open", null, { timeout: 10000 }).catch(() => {});
  const bk = await p.evaluate(() => { const b = haveBook("pg:84"); return b && b.chapters.map(i => [CHAPTERS[i].title, CHAPTERS[i].md]); });
  check(bk && bk.map(c => c[0]).join("|") === "Letter 1|Chapter I: THE WHALE|Chapter II" && /\*rejoice\*/.test(bk[0][1]), "one tap puts it in the library, in chapters", bk && bk.map(c => c[0]));
  check(bk && !bk.some(c => /gutenberg/i.test(c[1])), "without Gutenberg's licence pages");
  await p.click('.fget[data-src="pg:84"]'); await p.waitForTimeout(500);
  check(await p.evaluate(() => /Frankenstein/.test(toc.textContent) && /#b\//.test(curHash())), "the button then opens it");
  await p.context().close();
},
async audiobook() {
  section("Audiobooks from the Mac");
  const p = await device(), files = {}, blobs = {}, dir = path.join(ROOT, "audio"); let status = null, rev = 0;
  const cors = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "*" };
  await p.route("https://api.github.com/**", r => {
    const q = r.request(), u = new URL(q.url()), f = u.pathname.replace("/repos/me/notes/contents/", ""), send = (s, b) => r.fulfill({ status: s, headers: cors, contentType: "application/json", body: JSON.stringify(b) });
    if (q.method() === "OPTIONS") return send(200, {});
    const m = u.pathname.match(/\/git\/blobs\/(\w+)$/); if (m) return blobs[m[1]] ? r.fulfill({ status: 200, headers: cors, body: blobs[m[1]] }) : send(404, {});
    if (f === "status.json" && u.searchParams.get("ref") === "mac") return status ? send(200, { sha: "s", content: Buffer.from(JSON.stringify(status)).toString("base64") }) : send(404, {});
    if (q.method() === "PUT") { files[f] = JSON.parse(Buffer.from(JSON.parse(q.postData()).content, "base64").toString()); rev++; return send(200, {}); }
    if (q.method() === "DELETE") { delete files[f]; return send(200, {}); }
    return files[f] ? send(200, { sha: String(rev), content: Buffer.from(JSON.stringify(files[f])).toString("base64") }) : send(404, {});
  });
  await p.evaluate(() => { SY = { repo: "me/notes", key: "k", dev: "d", base: {}, at: Date.now(), err: "" }; store.set("sync", SY); });
  // a chapter that already has a recording gives us a real .m4a and map to hand over
  const slug = fs.readdirSync(dir).find(d => fs.existsSync(path.join(dir, d, "index.json"))), rec = JSON.parse(fs.readFileSync(path.join(dir, slug, "index.json"), "utf8")).chapters[0];
  await p.evaluate(id => { delete NARRATED[id]; nav(bookHash(BOOKS[chapterById(id).book])); }, rec.id); await p.waitForTimeout(500);
  const pick = async t => { await p.waitForFunction(t => [...document.querySelectorAll("#sheet .ml")].some(x => x.textContent.startsWith(t)), t); await p.evaluate(t => [...document.querySelectorAll("#sheet [data-mi]")].find(x => x.querySelector(".ml").textContent.startsWith(t)).click(), t); };
  await p.click("#tocNarr"); await pick("Only"); await pick("Heart"); await p.waitForFunction(() => curHash() === "#audio");
  const [name, job] = Object.entries(files).find(([k]) => k.startsWith("voice/job-")) || [], jid = name && name.slice(10, -5);
  const c = job && job.chapters[0];
  check(job && job.voice === "heart" && c.id === rec.id && c.chunks[0][0] === 0 && c.chunks.at(-1)[1] === c.words && /^[a-z0-9]{6,24}$/.test(jid), "the Mac gets the chapter as lines to speak", job && { v: job.voice, id: c.id, n: c.chunks.length });
  const st = (o, j) => ({ v: 1, seen: Date.now(), hold: "", voices: [], jobs: { [jid]: { state: "working", title: "T", voice: "heart", n: 1, done: {}, left: 600, ...j } }, ...o });
  status = st({ voices: undefined }, { frac: .42, ch: rec.id }); await p.evaluate(() => narrPull()); await p.waitForTimeout(200);
  check(/42%/.test(await p.textContent("#narrOut")) && /10 min left/.test(await p.textContent("#narrOut")) && /awake/.test(await p.textContent("#narrOut")), "progress and time left are shown", (await p.textContent("#narrOut")).slice(0, 200));
  await p.click('[data-nact="pause"]'); await p.waitForTimeout(400);
  check((files["voice/control.json"] || {}).paused?.[0] === jid && /Paused/.test(await p.textContent("#narrOut")), "Pause reaches the Mac");
  await p.click('[data-nact="resume"]'); await p.waitForTimeout(400); check(files["voice/control.json"].paused.length === 0, "Resume too");
  blobs.aaa = fs.readFileSync(path.join(dir, slug, rec.file)); blobs.bbb = fs.readFileSync(path.join(dir, slug, rec.map));
  status = st({ voices: undefined }, { state: "done", left: 0, done: { [rec.id]: { a: "aaa", m: "bbb", d: rec.dur, l: "Heart", b: 1 } } });
  await p.evaluate(() => narrPull()); await p.waitForFunction(id => !!myAudio[id], rec.id, { timeout: 8000 }).catch(() => {});
  check(await p.evaluate(async id => { const c = await caches.open(AUDIO_CACHE); return !!myAudio[id] && !!await c.match(new URL(myAudio[id].u, location.href).href); }, rec.id), "a finished chapter downloads by itself");
  await open(p, rec.id); check(await p.evaluate(() => ttsVoiceId() === "studio" && studioFor(cur).l === "Heart"), "and becomes the chapter's voice");
  await p.evaluate(() => nav("#audio")); await p.waitForTimeout(500);
  p.evaluate(() => document.querySelector('[data-nact="remove"]').click()); await p.waitForSelector('#sheet [data-act="ok"]'); await p.click('#sheet [data-act="ok"]'); await p.waitForTimeout(500);
  check(!files[name] && await p.evaluate(id => !!myAudio[id], rec.id), "removing it frees the Mac and keeps what is here");
  // what was made plays from the cache through the service worker, with no connection
  await p.context().close();
  const o = await device({ sw: true }); await o.evaluate(() => navigator.serviceWorker.ready); await o.waitForTimeout(1200); await o.reload(); await o.waitForFunction(() => booted);
  const ok = await o.evaluate(async ({ id, a, m }) => {
    const c = await caches.open(AUDIO_CACHE), bin = s => Uint8Array.from(atob(s), x => x.charCodeAt(0));
    await c.put(new URL("audio/mine/aaa.m4a", location.href).href, new Response(bin(a), { headers: { "Content-Type": "audio/mp4" } })); await c.put(new URL("audio/mine/bbb.json", location.href).href, new Response(bin(m)));
    delete NARRATED[id]; myAudio[id] = { u: "audio/mine/aaa.m4a", m: "audio/mine/bbb.json", d: 1, l: "Heart" }; nav("#c/" + encodeURIComponent(id)); await new Promise(r => setTimeout(r, 800)); ttsOpen(true);
    for (let i = 0; i < 60; i++) { await new Promise(r => setTimeout(r, 200)); if ($("ttsAudio").dataset.kind === "studio" && $("ttsAudio").currentTime > 1) return true; } return $("ttsAudio").dataset.kind + " " + ($("toast") || {}).textContent;
  }, { id: rec.id, a: blobs.aaa.toString("base64"), m: blobs.bbb.toString("base64") });
  check(ok === true, "it plays from the device", ok);
  await o.context().close();
},
async offline() {
  section("Import");
  const I = await device();
  const imp = await I.evaluate(async () => {
    pasteBook(); await new Promise(r => setTimeout(r, 50)); $("sheetIn").value = "A pasted article\n\nFirst paragraph here.\n\nSecond paragraph."; document.querySelector('#sheet [data-act="ok"]').click();
    let b; for (let i = 0; i < 100 && !b; i++) { await new Promise(r => setTimeout(r, 100)); b = Object.values(BOOKS).find(b => b.local); } return b && { t: b.title, md: CHAPTERS[b.chapters[0]].md };
  });
  check(imp && imp.t === "A pasted article" && /Second paragraph/.test(imp.md), "pasted text becomes a book", imp);
  await I.context().close();

  section("Offline");
  const O = await device({ sw: true });
  await O.evaluate(() => navigator.serviceWorker.ready); await O.waitForTimeout(1500);
  await O.reload(); await O.waitForFunction(() => booted && navigator.serviceWorker.controller);
  const feed = fs.existsSync(path.join(ROOT, "podcast")) && fs.readdirSync(path.join(ROOT, "podcast")).map(d => `podcast/${d}/feed.xml`).find(f => fs.existsSync(path.join(ROOT, f)));
  if (feed) {
    const tab = await O.context().newPage(); const r = await tab.goto(BASE + feed).catch(() => null);
    check(!r || !/<!doctype html>/i.test(await r.text().catch(() => "")), "a podcast feed opens as itself"); await tab.close();
  }
  await O.context().setOffline(true); await O.reload();
  check(await O.waitForFunction(() => booted && CHAPTERS.length > 0, null, { timeout: 15000 }).then(() => true, () => false), "the library opens with no connection");
  check(await O.evaluate(() => crossOriginIsolated), "the page is isolated (threads for the live voice)");
  await O.context().close();
},
};

const want = process.argv.slice(2), names = Object.keys(groups).filter(n => !want.length || want.includes(n));
if (!names.length) { console.error("groups: " + Object.keys(groups).join(", ")); failed++; }
await Promise.all(names.map(name => group.run([], async () => {
  try { await groups[name](); } catch (e) { failed++; log(`  FAIL ${name} stopped: ${e.stack || e}`); }
  console.log(group.getStore().join("\n"));
})));
if (errors.length) { failed++; console.log("\n  FAIL script errors in the page:", errors); }
await browser.close(); srv.kill();
console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
