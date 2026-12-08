#!/usr/bin/env python3
"""Cinematheque Herzliya adapter (Smarticket ticketing).

The home page lists every upcoming performance; each performance page draws the
public seat map (free / taken chairs). The page is only opened and read: nothing
is added to the cart, reserved or bought.
"""
import json
import pathlib
import re
import sys
import time

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import monitor  # noqa: E402

TENANT = "cinematheque_herzliya"
BRANCH = "סינמטק הרצליה"
BASE = "https://hcinema.smarticket.co.il"
MAX_SCREENINGS = 150
DELAY_S = 1.0

LINKS_JS = """() => [...new Set([...document.querySelectorAll('a[href*="id="]')]
  .map(a => a.href).filter(h => /[?&]id=\\d+/.test(h)))]"""

COUNT_JS = """() => {
  let free = 0, taken = 0;
  for (const e of document.querySelectorAll('table.chair_map .chair')) {
    const c = e.getAttribute('class') || '';
    if (/taken/.test(c)) taken++; else if (/empty/.test(c)) free++;
  }
  return {free, taken, title: document.title, text: document.body.innerText.slice(0, 6000)};
}"""


def read_one(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_selector("table.chair_map .chair", timeout=25000)
    page.wait_for_timeout(500)
    r = page.evaluate(COUNT_JS)
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})", r["text"])
    if not m or r["free"] + r["taken"] == 0:
        return None
    hall = re.search(r"אולם\s*\d+", r["text"])
    r["start"] = "%s-%02d-%02d %02d:%s:00" % (m.group(3), int(m.group(2)), int(m.group(1)),
                                               int(m.group(4)), m.group(5))
    r["movie"] = r["title"].split("•")[0].strip()
    r["hall"] = hall.group(0) if hall else ""
    return r


def main():
    t_now = monitor.now_il()
    lines, ok = [], 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(locale="he-IL", timezone_id="Asia/Jerusalem")
        page = ctx.new_page()
        page.goto(BASE + "/", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2000)
        links = page.evaluate(LINKS_JS)[:MAX_SCREENINGS]
        print("[herzliya] performances listed: %d" % len(links), flush=True)
        for url in links:
            pid = re.search(r"[?&]id=(\d+)", url).group(1)
            try:
                r = read_one(page, url)
            except Exception as e:
                print("[herzliya] %s failed: %s" % (pid, type(e).__name__), flush=True)
                continue
            if not r:
                continue
            try:
                if monitor.parse_il(r["start"]) <= t_now:
                    continue
            except ValueError:
                continue
            ok += 1
            lines.append(json.dumps({
                "ts": t_now.isoformat(timespec="seconds"), "tenant": TENANT, "id": pid,
                "movie": r["movie"], "hall": r["hall"], "branch": BRANCH, "start": r["start"],
                "total": r["free"] + r["taken"], "free": r["free"], "taken": r["taken"],
            }, ensure_ascii=False))
            time.sleep(DELAY_S)
        browser.close()
    print("[herzliya] snapshots ok: %d/%d" % (ok, len(links)), flush=True)
    if lines:
        with open(monitor.DATA / "snapshots.jsonl", "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    monitor.build_site_data()
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
