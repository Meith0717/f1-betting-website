"""One-off data fix for race_results.json.

Run inside the container (WORKDIR /app/src) or locally from src/:

    python fix_results_data.py            # fixes app/data/race_results.json
    RESULTS_FILE=/path/x.json python fix_results_data.py

What it does (writes atomically via JsonStore, which keeps a .bak backup):
  1. Drops cache entries whose race_id no longer exists in races.json
     (e.g. orphaned barcelona_catalunya_2026 duplicate of catalunya_2026).
  2. Drops error/empty entries (e.g. las_vegas_2026 "list index out of
     range") so they are refetched from the API on demand.
  3. Normalizes entry fields to the current _transform shape:
     position/driverNumber as strings, points as number, nested
     fastestLap object folded into fastLapTime/fastLapRank.
  4. Recomputes overall_fastest_lap (rank-1 entry, else fastest time).
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core import JsonStore

_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "data")
RESULTS_FILE = os.environ.get("RESULTS_FILE", os.path.join(_DATA_DIR, "race_results.json"))
RACES_FILE = os.path.join(_DATA_DIR, "races.json")
DRIVERS_FILE = os.environ.get("DRIVERS_FILE", os.path.join(_DATA_DIR, "drivers.json"))


def _norm_position(p):
    return None if p is None else str(p)


def _norm_points(p):
    try:
        f = float(p)
        return int(f) if f == int(f) else f
    except (TypeError, ValueError):
        return p


def _norm_entry(r):
    r = dict(r)
    r["position"] = _norm_position(r.get("position"))
    r["points"] = _norm_points(r.get("points"))
    if "driverNumber" in r:
        r["driverNumber"] = None if r["driverNumber"] is None else str(r["driverNumber"])
    nested = r.pop("fastestLap", None)
    if isinstance(nested, dict):
        r.setdefault("fastLapTime", nested.get("time"))
    return r


def _sync_drivers(results_by_race):
    """Add drivers present in race results but missing from drivers.json.

    drivers.json feeds both the display name lookup and the scoring engine's
    driver->team map, so a stale file shows wrong names and loses team points.
    """
    store = JsonStore(DRIVERS_FILE, default={"drivers": []})
    drivers = store.load().get("drivers", [])
    known = {d.get("driverId") for d in drivers}
    added = []
    for entry in results_by_race.values():
        for r in entry.get("results", []):
            did = r.get("driverId")
            if not did or did in known:
                continue
            name = (r.get("driverName") or "").split(" ", 1)
            surname = name[1] if len(name) > 1 else did
            drivers.append(
                {
                    "driverId": did,
                    "name": name[0],
                    "surname": surname,
                    "shortName": surname[:3].upper(),
                    "number": str(r.get("driverNumber") or "N/A"),
                    "teamId": r.get("teamId") or "Unknown",
                }
            )
            known.add(did)
            added.append(did)
    for d in drivers:
        if d.get("number") is not None:
            d["number"] = str(d["number"])
    store.save({"drivers": drivers})
    return added


def fix():
    store = JsonStore(RESULTS_FILE, default={})
    data = store.load()
    valid_ids = {r.get("id") for r in JsonStore(RACES_FILE, default={"races": []}).load().get("races", [])}

    removed_orphans, removed_errors, fixed = [], [], 0
    out = {}
    for rid, entry in data.items():
        if rid not in valid_ids:
            removed_orphans.append(rid)
            continue
        results = entry.get("results") or []
        if entry.get("error") or not results:
            removed_errors.append(rid)
            continue
        entry = dict(entry)
        entry.pop("error", None)
        results = [_norm_entry(r) for r in results]

        rank1 = next((r for r in results if str(r.get("fastLapRank")) == "1"), None)
        if rank1:
            entry["overall_fastest_lap"] = {"driverId": rank1.get("driverId"), "time": rank1.get("fastLapTime")}
        else:
            timed = [r for r in results if r.get("fastLapTime")]
            if timed:
                best = min(timed, key=lambda r: r["fastLapTime"])
                entry["overall_fastest_lap"] = {"driverId": best.get("driverId"), "time": best["fastLapTime"]}
            else:
                entry.pop("overall_fastest_lap", None)

        entry["results"] = results
        out[rid] = entry
        fixed += 1

    store.save(out)
    print(f"race_results.json: kept {fixed} races")
    print(f"  removed orphaned race_ids: {removed_orphans or 'none'}")
    print(f"  removed error/empty entries (will refetch): {removed_errors or 'none'}")

    added = _sync_drivers(out)
    print(f"drivers.json: added missing drivers from results: {added or 'none'}")


if __name__ == "__main__":
    fix()
