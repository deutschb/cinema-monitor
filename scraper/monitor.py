#!/usr/bin/env python3
"""Cinema seat-occupancy monitor.

Covers the cinemas that run on the "pres.global" ticketing system
(Cinema Lev, Tel Aviv Cinematheque, Cinema City). For every upcoming screening
it opens the public seat-selection page, waits for the page itself to load the
seat status, and counts free vs. taken seats. Nothing is purchased or reserved.

Output:
  data/snapshots.jsonl  - append-only log, one line per screening per run
  data/state.json       - known screenings per cinema
  docs/data.json        - aggregated file read by the dashboard (docs/index.html)
"""
import json
import pathlib
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DOCS = ROOT / "docs"
IL = ZoneInfo("Asia/Jerusalem")

# seed = a real screening id, used as the starting point for discovery.
TENANTS = {
    "lev": {"name": "קולנוע לב", "base": "https://ticket.lev.co.il", "seed": 611833},
    "cinematheque": {"name": "סינמטק תל אביב", "base": "https://cintlv.presglobal.store", "seed": 136215},
    "cinema_city": {"name": "סינמה סיטי", "base": "https://tickets.cinema-city.co.il", "seed": 908014},
}

NAMES = {**{k: v["name"] for k, v in TENANTS.items()}, "hot": "הוט סינמה", "ravhen": "רב חן", "planet": "פלאנט (יס פלאנט)", "cinematheque_herzliya": "סינמטק הרצליה"}

HORIZON_NEAR_H = 72        # normal runs: screenings in the next 3 days
HORIZON_FAR_D = 21         # one run per day covers the next 3 weeks
MAX_PROBES = 600           # id probes per cinema per run
MAX_MISSES = 400           # stop probing after this many empty ids in a row
PAGE_DELAY_S = 1.0         # politeness delay between pages
MAX_SNAPSHOTS_PER_TENANT = 250
MAX_TENANT_S = 25 * 60     # hard time limit per cinema per run
MAX_FAILS_IN_ROW = 6      # give up on a cinema after this many failures in a row

COUNT_JS = """() => {
  const hits = [...document.querySelectorAll('rect.seat-hit-area')];
  let free = 0, taken = 0;
  for (const h of hits) {
    const u = h.parentElement.querySelector('use');
    const c = u ? (u.getAttribute('class') || '') : '';
    if (/\\bua\\b/.test(c)) taken++; else if (/\\ba\\b/.test(c)) free++;
  }
  return {total: hits.length, free, taken};
}"""

META_JS = """async (id) => {
  try {
    const r = await fetch(`/api/presentations/${id}?referralMiniSiteId=0`);
    if (!r.ok) return null;
    const j = await r.json();
    return j.presentation || null;
  } catch (e) { return null; }
}"""

def now_il():
    return datetime.now(IL)


def parse_il(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IL)


def load_state():
    p = DATA / "state.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_state(state):
    DATA.mkdir(exist_ok=True)
    (DATA / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def new_context(browser):
    return browser.new_context(locale="he-IL", timezone_id="Asia/Jerusalem")


def discover(page, key, cfg, st):
    """Find upcoming screenings by probing sequential presentation ids."""
    base = cfg["base"]
    page.goto(f"{base}/order/{cfg['seed']}", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(1500)
    start = max(st.get("next_id", 0), cfg["seed"] - 300)
    misses, last_hit, pid, probes = 0, None, start, 0
    t_now = now_il()
    while probes < MAX_PROBES and misses < MAX_MISSES:
        meta = page.evaluate(META_JS, pid)
        probes += 1
        if meta and meta.get("dateTime"):
            misses, last_hit = 0, pid
            start_dt = parse_il(meta["dateTime"])
            if t_now - timedelta(hours=1) <= start_dt <= t_now + timedelta(days=HORIZON_FAR_D):
                st["screenings"][str(pid)] = {
                    "id": pid,
                    "movie": meta.get("featureName"),
                    "hall": meta.get("venueName"),
                    "branch": meta.get("locationName"),
                    "start": meta["dateTime"],
                }
        else:
            misses += 1
        pid += 1
        time.sleep(0.15)
    if last_hit:
        st["next_id"] = last_hit + 1
    # drop screenings that already started
    st["screenings"] = {k: v for k, v in st["screenings"].items()
                        if parse_il(v["start"]) > t_now - timedelta(minutes=30)}
    print(f"[{key}] probed {probes} ids, {len(st['screenings'])} upcoming screenings known")


def snapshot_one(page, base, pid):
    with page.expect_response(lambda r: "seats-status" in r.url, timeout=20000):
        page.goto(f"{base}/order/{pid}", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_selector("rect.seat-hit-area", timeout=20000)
    page.wait_for_timeout(600)
    return page.evaluate(COUNT_JS)


def run_tenant(browser, key, cfg, state, out_lines, full):
    st = state.setdefault(key, {"screenings": {}})
    ctx = new_context(browser)
    page = ctx.new_page()
    try:
        discover(page, key, cfg, st)
        t_now = now_il()
        horizon = timedelta(days=HORIZON_FAR_D) if full else timedelta(hours=HORIZON_NEAR_H)
        todo = sorted(
            (v for v in st["screenings"].values() if parse_il(v["start"]) - t_now <= horizon),
            key=lambda v: v["start"],
        )[:MAX_SNAPSHOTS_PER_TENANT]
        events = []

        def on_resp(r):
            if "/api/" in r.url and len(events) < 60:
                events.append("%s %s" % (r.status, r.url.split("?")[0].split("/api/")[-1]))

        def on_fail(r):
            if len(events) < 60:
                events.append("FAILED " + r.url.split("?")[0][-70:])

        def on_console(m):
            if m.type == "error" and len(events) < 60:
                events.append("console.error: " + m.text[:120])

        page.on("response", on_resp)
        page.on("requestfailed", on_fail)
        page.on("console", on_console)
        ok, fails, diag, t0 = 0, 0, 0, time.time()
        for v in todo:
            if time.time() - t0 > MAX_TENANT_S or fails >= MAX_FAILS_IN_ROW:
                print(f"[{key}] stopping early (fails in a row: {fails})", flush=True)
                break
            events.clear()
            try:
                res = snapshot_one(page, cfg["base"], v["id"])
            except Exception as e:  # keep going on single failures
                fails += 1
                print(f"[{key}] {v['id']} failed: {type(e).__name__}", flush=True)
                if diag < 2:
                    diag += 1
                    try:
                        body = page.inner_text("body")[:200].replace("\n", " ")
                    except Exception:
                        body = "?"
                    print(f"[{key}] DIAG url={page.url.split('?')[0]} title={page.title()!r} body={body!r}", flush=True)
                    for ev in events[:25]:
                        print(f"[{key}] DIAG   {ev}", flush=True)
                continue
            if res["total"] == 0:
                fails += 1
                continue
            fails = 0
            ok += 1
            out_lines.append(json.dumps({
                "ts": t_now.isoformat(timespec="seconds"),
                "tenant": key, "id": v["id"], "movie": v["movie"], "hall": v["hall"],
                "branch": v["branch"], "start": v["start"],
                "total": res["total"], "free": res["free"], "taken": res["taken"],
            }, ensure_ascii=False))
            time.sleep(PAGE_DELAY_S)
        print(f"[{key}] snapshots ok: {ok}/{len(todo)}")
        return ok
    finally:
        ctx.close()


try:
    CAPACITY = json.loads((pathlib.Path(__file__).resolve().parent / "capacity.json").read_text(encoding="utf-8"))
except Exception:
    CAPACITY = {}


def build_site_data():
    """Aggregate snapshots.jsonl into docs/data.json for the dashboard."""
    p = DATA / "snapshots.jsonl"
    if not p.exists():
        return
    detail_cutoff = now_il() - timedelta(days=45)  # keep full history curve only for recent screenings
    scr = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("est") and r.get("total") == 100:  # rescale old 100-scale records with measured hall size
            cap = CAPACITY.get(f"{r['branch']}|{r['hall']}")
            if cap:
                r = dict(r, taken=int(round(r["taken"] * cap / 100)), total=int(cap), est=False)
        start = parse_il(r["start"])
        k = f"{r['tenant']}:{r['id']}"
        s = scr.setdefault(k, {
            "key": k, "tenant": r["tenant"], "cinema": NAMES.get(r["tenant"], r["tenant"]),
            "branch": r["branch"], "hall": r["hall"], "movie": r["movie"],
            "start": start.isoformat(timespec="minutes"), "capacity": r["total"],
            "sold": 0, "history": [], "est": bool(r.get("est")),
        })
        s["capacity"] = r["total"]
        s["sold"] = r["taken"]
        s["history"].append([r["ts"], r["taken"]])
    for s in scr.values():  # long-term memory: old screenings keep only first and last point
        if datetime.fromisoformat(s["start"]) < detail_cutoff and len(s["history"]) > 2:
            s["history"] = [s["history"][0], s["history"][-1]]
    DOCS.mkdir(exist_ok=True)
    out = {"generated": now_il().isoformat(timespec="minutes"), "demo": False,
           "screenings": sorted(scr.values(), key=lambda s: s["start"])}
    (DOCS / "data.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"docs/data.json: {len(scr)} screenings")


def main():
    DATA.mkdir(exist_ok=True)
    state = load_state()
    full = now_il().hour in (3, 4) or "--full" in sys.argv
    lines, total_ok = [], 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for key, cfg in TENANTS.items():
            try:
                total_ok += run_tenant(browser, key, cfg, state, lines, full)
            except Exception as e:
                print(f"[{key}] tenant failed: {type(e).__name__}: {e}")
        browser.close()
    if lines:
        with open(DATA / "snapshots.jsonl", "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    save_state(state)
    build_site_data()
    if total_ok == 0:
        print("No snapshots collected - the site may be blocking this runner.")
        sys.exit(1)


if __name__ == "__main__":
    main()
