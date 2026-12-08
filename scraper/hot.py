#!/usr/bin/env python3
"""Hot Cinema adapter.

Hot uses a different ticketing flow: pick a showtime on the movie page, choose a
ticket, continue to the seat map. To see the seat map one ticket must be added to
the (anonymous) cart, which holds one seat for a few minutes. Every screening is
therefore opened in a fresh browser context that is closed right after counting,
and nothing is ever paid for. To keep the load low, each run samples at most
MAX_SCREENINGS screenings out of everything scheduled in the next DAYS_AHEAD days.
"""
import json
import pathlib
import random
import re
import sys
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import monitor  # noqa: E402

BASE = "https://www.hotcinema.co.il"
DAYS_AHEAD = 3
MAX_SCREENINGS = 60
DELAY_S = 2.0

LIST_JS = """() => {
  const d = (document.querySelector('.movie-date') || {textContent: ''}).textContent;
  const rows = [...document.querySelectorAll('tr')].filter(r => r.querySelector('.dates a'));
  return {date: d, rows: rows.map(r => ({
    branch: r.cells[0].textContent.trim(),
    version: r.cells[1] ? r.cells[1].textContent.trim() : '',
    hours: [...r.querySelectorAll('.dates a')].map(a => a.textContent.trim())
  }))};
}"""

CLICK_JS = """([branch, version, hour]) => {
  const rows = [...document.querySelectorAll('tr')].filter(r => r.querySelector('.dates a'));
  for (const r of rows) {
    if (r.cells[0].textContent.trim() !== branch) continue;
    if ((r.cells[1] ? r.cells[1].textContent.trim() : '') !== version) continue;
    for (const a of r.querySelectorAll('.dates a')) {
      if (a.textContent.trim() === hour) { a.click(); return true; }
    }
  }
  return false;
}"""

COUNT_JS = """() => {
  const root = document.querySelector('.seat-plan--inner');
  if (!root) return {total: 0, free: 0, taken: 0};
  const els = [...root.querySelectorAll('.status')];
  let free = 0, taken = 0;
  for (const e of els) {
    const c = e.getAttribute('class') || '';
    if (/booked/.test(c)) taken++; else if (/available/.test(c)) free++;
  }
  return {total: els.length, free, taken};
}"""

MOVIES_JS = """() => [...new Set([...document.querySelectorAll('a[href*="/movie/"]')]
  .map(a => a.getAttribute('href')))]"""

NEXT_DAY = "a.prev-date"   # on the RTL site, "prev" moves one day forward


def iso_date(text):
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text or "")
    if not m:
        return None
    return "%s-%02d-%02d" % (m.group(3), int(m.group(2)), int(m.group(1)))


def movie_urls(page):
    page.goto(BASE + "/ShowingNow", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    out = {}
    for h in page.evaluate(MOVIES_JS):
        m = re.search(r"/movie/(\d+)/([^/?#]+)", h or "")
        if m:
            out[m.group(1)] = "%s/movie/%s/%s" % (BASE, m.group(1), m.group(2))
    return out


def go_to_day(page, day_index):
    for _ in range(day_index):
        page.evaluate("() => document.querySelector('a.prev-date').click()")
        page.wait_for_timeout(1200)


def movie_screenings(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_selector(".dates a", state="attached", timeout=20000)
    title = page.title().split("|")[-1].strip()
    found = []
    for d in range(DAYS_AHEAD):
        if d > 0:
            if not page.query_selector(NEXT_DAY):
                break
            page.evaluate("() => document.querySelector('a.prev-date').click()")
            page.wait_for_timeout(1200)
        data = page.evaluate(LIST_JS)
        date = iso_date(data["date"])
        if not date:
            continue
        for r in data["rows"]:
            for hour in r["hours"]:
                found.append({"day": d, "date": date, "branch": r["branch"],
                              "version": r["version"], "hour": hour})
    return title, found


def snapshot(browser, url, s):
    ctx = browser.new_context(locale="he-IL", timezone_id="Asia/Jerusalem")
    try:
        page = ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_selector(".dates a", state="attached", timeout=20000)
        go_to_day(page, s["day"])
        if not page.evaluate(CLICK_JS, [s["branch"], s["version"], s["hour"]]):
            return None
        page.wait_for_url(re.compile(r"tickets\.hotcinema\.co\.il"), timeout=30000)
        page.wait_for_selector("button.quantity-btn:not([disabled])", timeout=30000)
        hall = page.title().split(" at ")[-1].strip()
        page.locator("button.quantity-btn:not([disabled])").first.click()
        page.wait_for_timeout(800)
        page.click("button:has-text('המשך')", timeout=10000)
        page.wait_for_selector(".seat-plan--inner .status", timeout=30000)
        page.wait_for_timeout(500)
        res = page.evaluate(COUNT_JS)
        res["hall"] = hall
        return res
    finally:
        ctx.close()   # abandons the cart, the held seat is released automatically


def main():
    t_now = monitor.now_il()
    lines = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(locale="he-IL", timezone_id="Asia/Jerusalem")
        page = ctx.new_page()
        movies = movie_urls(page)
        print("[hot] movies found: %d" % len(movies), flush=True)
        todo = []
        diag = 0
        for mid, url in movies.items():
            try:
                title, found = movie_screenings(page, url)
            except Exception as e:
                print("[hot] movie %s skipped: %s" % (mid, repr(e)[:150].replace(chr(10), ' ')), flush=True)
                if diag < 2:
                    diag += 1
                    try:
                        n = page.evaluate("() => document.querySelectorAll('.dates a').length")
                        print("[hot] DIAG title=%r dates_links=%s" % (page.title()[:60], n), flush=True)
                    except Exception:
                        pass
                continue
            for f in found:
                start = "%s %s:00" % (f["date"], f["hour"])
                try:
                    if monitor.parse_il(start) <= t_now:
                        continue
                except ValueError:
                    continue
                todo.append(dict(f, movie=title, movie_id=mid, url=url, start=start,
                                 id="%s|%s|%s|%s" % (mid, f["branch"], f["version"], start)))
            time.sleep(0.5)
        ctx.close()
        print("[hot] screenings found: %d, sampling %d" % (len(todo), min(len(todo), MAX_SCREENINGS)), flush=True)
        if len(todo) > MAX_SCREENINGS:
            todo = random.sample(todo, MAX_SCREENINGS)
        todo.sort(key=lambda s: s["start"])
        ok = 0
        for s in todo:
            try:
                res = snapshot(browser, s["url"], s)
            except Exception as e:
                print("[hot] %s failed: %s" % (s["id"], type(e).__name__), flush=True)
                continue
            if not res or res["total"] == 0:
                continue
            ok += 1
            lines.append(json.dumps({
                "ts": t_now.isoformat(timespec="seconds"), "tenant": "hot", "id": s["id"],
                "movie": s["movie"], "hall": res["hall"], "branch": s["branch"], "start": s["start"],
                "total": res["total"], "free": res["free"], "taken": res["taken"],
            }, ensure_ascii=False))
            time.sleep(DELAY_S)
        browser.close()
    print("[hot] snapshots ok: %d/%d" % (ok, len(todo)), flush=True)
    if lines:
        with open(monitor.DATA / "snapshots.jsonl", "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    monitor.build_site_data()
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
