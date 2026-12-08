"""Builds output/garmin-rollups.md: weekly totals for the last 30 days and monthly totals for the last
3 months, plus 30-day vs 90-day baselines. It's the longer-range context for an AI coach; the coach reads
the raw JSONL lines directly for the last couple of weeks.

Run after garminsync.py (see the README's cron lines). push.sh copies it to the vault with the JSONL files.
Standard library only.

    python rollups.py                 # reads/writes store.OUTPUT_DIR
    python rollups.py --output-dir ./output
"""
import argparse
import glob
import json
import os
from datetime import date, datetime, timedelta
from statistics import mean, median

import store

RUN_HR_CAP = 160        # easy-run HR cap; minutes in zones starting at or above this count as "over cap"
SHORT_SLEEP_H = 7.0
LATE_BEDTIME = "00:30"  # sleep starts after midnight and later than this count as late nights
RUN_TYPES = {"running", "treadmill_running", "trail_running", "track_running"}
LIFT_TYPES = {"strength_training"}
ROLLUPS_NAME = "garmin-rollups.md"


# ---------- helpers ----------

def g(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def load(output_dir, pattern):
    rows = []
    for path in sorted(glob.glob(os.path.join(output_dir, pattern))):
        rows += store.read_jsonl(path)
    return rows


def avg(vals, nd=1):
    vals = [v for v in vals if isinstance(v, (int, float))]
    if not vals:
        return None
    r = round(mean(vals), nd)
    return int(r) if nd == 0 else r


def fmt(v):
    return "-" if v is None else str(v)


def to_date(s):
    return datetime.strptime(s, "%Y-%m-%d").date()


def watch_worn(day):
    return g(day, "movement", "steps") is not None or g(day, "sleep", "hours") is not None


def mins_over_cap(act):
    return sum(z.get("mins") or 0 for z in act.get("hr_zones") or []
               if z.get("min_bpm") is not None and z["min_bpm"] >= RUN_HR_CAP)


def pace_from(mins, miles):
    if not mins or not miles:
        return None
    p = mins / miles
    s = int(round(p * 60))
    return f"{s // 60}:{s % 60:02d}"


def late_night(start):
    """Sleep start like "01:10" counts as late; "23:19" doesn't."""
    return bool(start) and start < "12:00" and start > LATE_BEDTIME


# ---------- one period ----------

def summarize(days, acts):
    worn = [d for d in days if watch_worn(d)]
    lifts = [a for a in acts if a.get("type") in LIFT_TYPES]
    runs = [a for a in acts if a.get("type") in RUN_TYPES]
    other = sorted({a.get("type", "?").replace("_", " ") for a in acts if a.get("type") not in LIFT_TYPES | RUN_TYPES})

    run_mins = sum(a.get("duration_mins") or 0 for a in runs)
    run_moving = sum(g(a, "metrics", "moving_mins") or a.get("duration_mins") or 0 for a in runs)
    run_miles = sum(g(a, "metrics", "distance_miles") or 0 for a in runs)
    sleeps = [d["sleep"] for d in days if g(d, "sleep", "hours")]
    weights = [(d["date"], g(d, "body_weight", "lbs")) for d in days if g(d, "body_weight", "lbs")]

    return {
        "days": len(days),
        "watch_days": len(worn),
        "lifts": len(lifts),
        "lift_mins": round(sum(a.get("duration_mins") or 0 for a in lifts)),
        "lift_sets": sum(g(a, "strength", "total_sets") or 0 for a in lifts),
        "lift_volume": round(sum(g(a, "strength", "total_volume_lbs") or 0 for a in lifts)),
        "runs": len(runs),
        "run_mins": round(run_mins),
        "run_miles": round(run_miles, 1),
        "run_pace": pace_from(run_moving, run_miles),
        "run_hr": avg([g(a, "heart_rate", "avg") for a in runs], 0),
        "run_cadence": avg([g(a, "metrics", "cadence_spm") for a in runs], 0),
        "run_over_cap": round(sum(mins_over_cap(a) for a in runs), 1),
        "other": ", ".join(other) or "-",
        "weigh_ins": len(weights),
        "weight_avg": avg([w for _, w in weights]),
        "weight_first": weights[0] if weights else None,
        "weight_last": weights[-1] if weights else None,
        "sleep_h": avg([s["hours"] for s in sleeps], 2),
        "sleep_score": avg([s.get("score") for s in sleeps], 0),
        "short_nights": sum(1 for s in sleeps if s["hours"] < SHORT_SLEEP_H),
        "late_nights": sum(1 for s in sleeps if late_night(s.get("start"))),
        "tracked_nights": len(sleeps),
        "hrv": avg([g(d, "hrv", "last_night_avg_ms") for d in days], 0),
        "rhr": avg([g(d, "heart_rate", "resting") for d in days], 1),
        "steps": avg([g(d, "movement", "steps") for d in worn], 0),
        "stress": avg([g(d, "stress", "avg") for d in worn if (g(d, "stress", "avg") or -1) >= 0], 0),
        "readiness": avg([g(d, "training_readiness", "score") for d in worn], 0),
        "intensity": (sum(g(d, "movement", "intensity_minutes", "moderate") or 0 for d in days),
                      sum(g(d, "movement", "intensity_minutes", "vigorous") or 0 for d in days)),
    }


def period_row(label, s):
    w_chg = "-"
    if s["weight_first"] and s["weight_last"] and s["weight_first"][0] != s["weight_last"][0]:
        w_chg = f"{s['weight_last'][1] - s['weight_first'][1]:+.1f}"
    return "| " + " | ".join(map(str, [
        label,
        s["lifts"], s["lift_sets"] or "-", f"{s['lift_volume']:,}" if s["lift_volume"] else "-",
        s["runs"], s["run_mins"], s["run_miles"], fmt(s["run_pace"]), fmt(s["run_hr"]), fmt(s["run_cadence"]), s["run_over_cap"],
        s["other"],
        fmt(s["weight_avg"]), w_chg, s["weigh_ins"],
        fmt(s["sleep_h"]), f"{s['short_nights']}/{s['tracked_nights']}", s["late_nights"],
        fmt(s["hrv"]), fmt(s["rhr"]), fmt(s["steps"]), f"{s['watch_days']}/{s['days']}",
    ])) + " |"


PERIOD_HEADER = (
    "| Period | Lifts | Sets | Volume lb | Runs | Run min | Run mi | Pace /mi | Run HR | Cadence | Min >" + str(RUN_HR_CAP) +
    " | Other | Wt avg | Wt chg | Weigh-ins | Sleep h | <7h nights | Late nights | HRV | RHR | Steps/day | Watch days |\n"
    + "|---" * 22 + "|"
)


# ---------- document ----------

def build(output_dir):
    wellness = {d["date"]: d for d in load(output_dir, "*-daily-wellness.jsonl") if d.get("date")}
    acts = sorted((a for a in load(output_dir, "*-YTD-backlog.jsonl") if a.get("date")), key=lambda a: a["date"])
    if not wellness:
        raise SystemExit(f"No *-daily-wellness.jsonl in {output_dir}")

    end = max(to_date(max(wellness)), to_date(acts[-1]["date"]) if acts else date.min)

    def span(start, stop):
        """Days and activities with start <= date <= stop."""
        ds = [wellness[k] for k in sorted(wellness) if start <= to_date(k) <= stop]
        ac = [a for a in acts if start <= to_date(a["date"]) <= stop]
        return ds, ac

    # Last 30 days, Monday-start weeks
    start30 = end - timedelta(days=29)
    week_rows = []
    wk = start30 - timedelta(days=start30.weekday())
    while wk <= end:
        lo, hi = max(wk, start30), min(wk + timedelta(days=6), end)
        label = f"{lo:%m/%d}-{hi:%m/%d}" + (" (partial)" if (hi - lo).days < 6 else "")
        week_rows.append(period_row(label, summarize(*span(lo, hi))))
        wk += timedelta(days=7)
    s30 = summarize(*span(start30, end))

    # Last 90 days by calendar month (first and last months clipped to the window)
    start90 = end - timedelta(days=89)
    month_rows = []
    m = date(start90.year, start90.month, 1)
    while m <= end:
        nxt = date(m.year + (m.month == 12), 1 if m.month == 12 else m.month + 1, 1)
        lo, hi = max(m, start90), min(nxt - timedelta(days=1), end)
        label = f"{m:%b %Y}"
        if lo > m:
            label += f" (from {lo:%m/%d})"
        if hi < nxt - timedelta(days=1):
            label += " (to date)"
        month_rows.append(period_row(label, summarize(*span(lo, hi))))
        m = nxt
    s90 = summarize(*span(start90, end))

    # 90-day trend points
    d90, a90 = span(start90, end)
    vo2 = [(d["date"], d["vo2_max"]) for d in d90 if d.get("vo2_max")]
    runs90 = [a for a in a90 if a.get("type") in RUN_TYPES and g(a, "metrics", "distance_miles")]
    w90 = [(d["date"], g(d, "body_weight", "lbs")) for d in d90 if g(d, "body_weight", "lbs")]
    weeks90 = max((end - start90).days / 7, 1)
    latest = wellness[max(wellness)]

    def per_week(n):
        return round(n / weeks90, 1)

    trends = []
    if len(w90) >= 2:
        (d0, w0), (d1, w1) = w90[0], w90[-1]
        wks = max((to_date(d1) - to_date(d0)).days / 7, 1)
        trends.append(f"- **Weight:** {w0} lb ({d0}) to {w1} lb ({d1}), {w1 - w0:+.1f} lb, about {(w1 - w0) / wks:+.2f} lb/week "
                      f"({len(w90)} weigh-ins in 90 days)")
    if vo2:
        trends.append(f"- **VO2 max:** {vo2[0][1]} ({vo2[0][0]}) to {vo2[-1][1]} ({vo2[-1][0]})")
    if runs90:
        first, last = runs90[:3], runs90[-3:]

        def run_stats(rs):
            mins = sum(g(a, "metrics", "moving_mins") or a.get("duration_mins") or 0 for a in rs)
            mi = sum(g(a, "metrics", "distance_miles") or 0 for a in rs)
            return pace_from(mins, mi), avg([g(a, "heart_rate", "avg") for a in rs], 0), avg([g(a, "metrics", "cadence_spm") for a in rs], 0)
        p0, h0, c0 = run_stats(first)
        p1, h1, c1 = run_stats(last)
        trends.append(f"- **Runs:** first 3 in window {p0}/mi at {h0} bpm, cadence {c0}; last 3 {p1}/mi at {h1} bpm, cadence {c1}")
    trends += [
        f"- **Per week (90 days):** {per_week(s90['lifts'])} lifts, {per_week(s90['runs'])} runs, "
        f"{per_week(s90['run_mins'])} run min, {per_week(s90['lift_sets'])} sets",
        f"- **Watch worn:** {s90['watch_days']} of {s90['days']} days",
        f"- **Latest Garmin status ({latest['date']}):** {latest.get('training_status') or '-'}; load focus "
        f"{g(latest, 'load_balance', 'feedback') or '-'}; acute {fmt(g(latest, 'training_load', 'acute'))} / chronic (est.) "
        f"{fmt(g(latest, 'training_load', 'chronic_estimated'))}, ratio {fmt(g(latest, 'training_load', 'acute_chronic_ratio_estimated'))}",
    ]

    baseline_rows = [
        ("Sleep h", s30["sleep_h"], s90["sleep_h"]),
        ("Sleep score", s30["sleep_score"], s90["sleep_score"]),
        ("Nights <7h (share)", f"{s30['short_nights']}/{s30['tracked_nights']}", f"{s90['short_nights']}/{s90['tracked_nights']}"),
        ("HRV ms", s30["hrv"], s90["hrv"]),
        ("Resting HR", s30["rhr"], s90["rhr"]),
        ("Steps/day (watch days)", s30["steps"], s90["steps"]),
        ("Avg stress", s30["stress"], s90["stress"]),
        ("Readiness", s30["readiness"], s90["readiness"]),
        ("Lifts/week", round(s30["lifts"] / (30 / 7), 1), per_week(s90["lifts"])),
        ("Runs/week", round(s30["runs"] / (30 / 7), 1), per_week(s90["runs"])),
        ("Intensity min mod/vig", f"{s30['intensity'][0]}/{s30['intensity'][1]}", f"{s90['intensity'][0]}/{s90['intensity'][1]}"),
    ]

    out = [
        "---",
        f"generated: {datetime.now():%Y-%m-%d %H:%M}",
        f"data_through: {end.isoformat()}",
        "generator: aiworkoutsync/rollups.py",
        "---",
        "# Garmin Rollups",
        "*Longer-range context, regenerated after every sync; don't edit by hand. For the last two weeks, read the raw "
        "`*-daily-wellness.jsonl` and `*-YTD-backlog.jsonl` lines. Lift volume uses Garmin's set data; its exercise names "
        "are guesses, so per-exercise detail comes from the training log.*",
        "",
        "## Last 30 days",
        f"*{start30:%b %d} to {end:%b %d}. Weekly rows; partial weeks are marked.*",
        "",
        PERIOD_HEADER,
        *week_rows,
        period_row("**30-day total**", s30),
        "",
        "### Last 30 days vs 90-day baseline",
        "| Metric | Last 30 days | Last 90 days |",
        "|---|---|---|",
        *(f"| {k} | {fmt(a)} | {fmt(b)} |" for k, a, b in baseline_rows),
        "",
        "## Last 3 months",
        f"*{start90:%b %d} to {end:%b %d}.*",
        "",
        PERIOD_HEADER,
        *month_rows,
        period_row("**90-day total**", s90),
        "",
        "### 90-day trends",
        *trends,
        "",
    ]
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--output-dir", default=store.OUTPUT_DIR, help="Folder with the year JSONL files (default: store.OUTPUT_DIR)")
    a = p.parse_args()
    path = os.path.join(a.output_dir, ROLLUPS_NAME)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(build(a.output_dir))
    os.replace(tmp, path)  # atomic, so push.sh never copies a half-written file
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
