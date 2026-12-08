#!/usr/bin/env python3
"""Rav-Hen and Planet (Yes Planet) adapter.

Both chains publish their showtimes through the same public JSON service that
their own websites use. For each screening it returns the hall, the start time
and the share of seats that are still free (availabilityRatio). Nothing is
scraped from seat maps and nothing is reserved or bought.

The service does not tell us how many seats a hall has. Seat counts were read
once from the seat maps and are stored in capacity.json (key "cinema|hall");
sold seats = (1 - free share) * seats. For a hall missing from that file the
occupancy is stored on a scale of 100 and the record is flagged est=True.
"""
import json
import pathlib
import sys
import time
import urllib.request
from datetime import timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import monitor  # noqa: E402

SITES = {
    "ravhen": {"name": "רב חן", "origin": "https://www.rav-hen.co.il", "prefix": "/rh", "code": "10104"},
    "planet": {"name": "פלאנט (יס פלאנט)", "origin": "https://www.planetcinema.co.il", "prefix": "/il", "code": "10100"},
}
DAYS_NEAR = 3
DAYS_FULL = 14
DELAY_S = 0.5
UA = "Mozilla/5.0 (compatible; cinema-monitor/1.0)"
CAP_FILE = pathlib.Path(__file__).resolve().parent / "capacity.json"
CAP = json.loads(CAP_FILE.read_text(encoding="utf-8")) if CAP_FILE.exists() else {}


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def collect(key, cfg, t_now, days):
    api = "%s%s/data-api-service/v1/quickbook/%s" % (cfg["origin"], cfg["prefix"], cfg["code"])
    until = (t_now + timedelta(days=400)).strftime("%Y-%m-%d")
    cinemas = get_json("%s/cinemas/with-event/until/%s" % (api, until))["body"]["cinemas"]
    print("[%s] cinemas: %d" % (key, len(cinemas)), flush=True)
    ts = t_now.isoformat(timespec="seconds")
    lines = []
    for c in cinemas:
        for d in range(days):
            day = (t_now + timedelta(days=d)).strftime("%Y-%m-%d")
            try:
                body = get_json("%s/film-events/in-cinema/%s/at-date/%s?attr=&lang=he_IL" % (api, c["id"], day))["body"]
            except Exception as e:
                print("[%s] %s %s failed: %s" % (key, c["id"], day, type(e).__name__), flush=True)
                continue
            films = {f["id"]: f.get("name", "") for f in body.get("films", [])}
            for ev in body.get("events", []):
                start = ev["eventDateTime"].replace("T", " ")[:16] + ":00"
                try:
                    if monitor.parse_il(start) <= t_now:
                        continue
                except ValueError:
                    continue
                ratio = ev.get("availabilityRatio")
                if ratio is None and not ev.get("soldOut"):
                    continue
                cap = CAP.get("%s|%s" % (c.get("displayName", ""), ev.get("auditorium", "")))
                total = int(cap) if cap else 100
                taken = total if ev.get("soldOut") else int(round((1 - float(ratio)) * total))
                taken = max(0, min(total, taken))
                rec = {
                    "ts": ts, "tenant": key, "id": "%s|%s" % (c["id"], ev["id"]),
                    "movie": films.get(ev.get("filmId"), ev.get("filmId", "")),
                    "hall": ev.get("auditorium", ""), "branch": c.get("displayName", ""),
                    "start": start, "total": total, "free": total - taken, "taken": taken,
                }
                if not cap:
                    rec["est"] = True
                lines.append(json.dumps(rec, ensure_ascii=False))
            time.sleep(DELAY_S)
    return lines


def main():
    t_now = monitor.now_il()
    days = DAYS_FULL if (t_now.hour in (3, 4) or "--full" in sys.argv) else DAYS_NEAR
    lines = []
    for key, cfg in SITES.items():
        try:
            got = collect(key, cfg, t_now, days)
            print("[%s] screenings recorded: %d" % (key, len(got)), flush=True)
            lines += got
        except Exception as e:
            print("[%s] failed: %s: %s" % (key, type(e).__name__, str(e)[:200]), flush=True)
    if lines:
        with open(monitor.DATA / "snapshots.jsonl", "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    monitor.build_site_data()
    if not lines:
        sys.exit(1)


if __name__ == "__main__":
    main()
