#!/usr/bin/env python3
"""Carpex Points scorer.

Reads F3 attendance (CSV export or BigQuery), the admin event sheet and the
approved form submissions, and writes site/data/leaderboard.json.

  python scoring/score.py --attendance data/attendance.csv \
      --admin-events data/admin_events.csv --submissions data/submissions.csv
  python scoring/score.py --bigquery          # nightly GitHub Action
"""
import argparse, csv, io, json, re, sys, urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parent.parent
MONTHS = ["", "January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


# ---------------------------------------------------------------- loading
def read_table(src):
    """Local path or a published Google Sheet CSV URL. Missing -> empty frame."""
    if not src:
        return pd.DataFrame()
    if src.startswith("http"):
        with urllib.request.urlopen(src) as r:
            return pd.read_csv(io.StringIO(r.read().decode("utf-8")))
    p = Path(src)
    return pd.read_csv(p) if p.exists() else pd.DataFrame()


def load_attendance(args, cfg):
    if args.bigquery:
        from google.cloud import bigquery
        sql = (ROOT / "scoring" / "query.sql").read_text()
        sql = sql.replace("{{TABLE_PREFIX}}", args.table_prefix)
        job = bigquery.Client().query(sql, job_config=bigquery.QueryJobConfig(
            maximum_bytes_billed=1_000_000_000,   # safety cap: refuse any query over 1 GB
            query_parameters=[bigquery.ScalarQueryParameter("year", "INT64", cfg["year"])]))
        return job.to_dataframe()
    return pd.read_csv(args.attendance)


# ---------------------------------------------------------------- helpers
def norm(s):
    s = "" if pd.isna(s) else str(s)
    s = re.sub(r"\(.*?\)", "", s.lower())
    s = re.sub(r"^backblast!?", "", s.strip())
    return re.sub(r"[^a-z0-9]", "", s)


def flag(v):
    return (not pd.isna(v)) and str(v).lower() in ("1", "1.0", "true")


def has(text, word):
    return word.lower() in [t.strip().lower() for t in str(text or "").split(",")]


class UF:
    def __init__(self, n): self.p = list(range(n))
    def f(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]; a = self.p[a]
        return a
    def u(self, a, b): self.p[self.f(a)] = self.f(b)


# ---------------------------------------------------------------- posts
def build_posts(df, cfg, designations):
    """Collapse duplicate logs of the same workout into one post per PAX."""
    home = cfg["home_region"]
    wild = {w.lower() for w in cfg["downrange"]["wildcard_aos"]}
    prefix = cfg["downrange"]["target_prefix"].lower()
    not_ao = {a.lower() for a in cfg["not_real_aos"]}
    non_workout = {t.lower() for t in cfg["non_workout_types"]}

    df = df.copy()
    df["ao_name"] = df["ao_name"].fillna("")
    aol = df["ao_name"].str.lower()
    df["kind"] = "real"
    df.loc[aol.isin(wild), "kind"] = "wild"
    df.loc[aol.str.startswith(prefix), "kind"] = "target"
    df["target"] = df["ao_name"].where(df["kind"] == "target", "").str[len(prefix):].str.strip()
    df["aokey"] = [("" if (k != "real" or a.lower() in not_ao) else norm(a))
                   for k, a in zip(df["kind"], df["ao_name"])]
    df["namekey"] = df["event_name"].map(norm)
    df["excluded"] = df["excluded_from_stats"].map(flag)
    if designations:
        df.loc[df["event_id"].isin(designations.get("exclude", set())), "excluded"] = True
        df.loc[df["event_id"].isin(designations.get("include", set())), "excluded"] = False

    posts = []
    for (uid, day), g in df.groupby(["user_id", "start_date"], sort=False):
        recs = g.to_dict("records")
        n = len(recs); uf = UF(n)
        # 1) same AO or same event name => same workout (shared AOs, repeat backblasts)
        for i in range(n):
            for j in range(i + 1, n):
                a, b = recs[i], recs[j]
                if a["kind"] == b["kind"] == "real" and a["aokey"] and a["aokey"] == b["aokey"]:
                    uf.u(i, j)
                elif len(a["namekey"]) >= 6 and a["namekey"] == b["namekey"]:
                    uf.u(i, j)
        real = [i for i in range(n) if recs[i]["kind"] == "real"]
        # 2) "Downrange - X" shadows join a real post in region X
        for i in range(n):
            if recs[i]["kind"] == "target":
                m = [j for j in real if recs[j]["region_name"] == recs[i]["target"]
                     or (recs[j]["region_name"] == home and recs[i]["target"] == home)]
                if m: uf.u(i, m[0])
        # 3) wildcard shadows (#downrange) join a post outside the logging region
        for i in range(n):
            if recs[i]["kind"] == "wild" and uf.f(i) == i:
                m = [j for j in real if recs[j]["region_name"] != recs[i]["region_name"]]
                m = m or [j for j in range(n) if j != i and recs[j]["kind"] == "target"]
                if m: uf.u(i, m[0])

        groups = defaultdict(list)
        for i in range(n): groups[uf.f(i)].append(recs[i])
        for grp in groups.values():
            if all(r["excluded"] for r in grp):
                continue
            reals = [r for r in grp if r["kind"] == "real"]
            pick = (next((r for r in reals if r["region_name"] == home), None)
                    or (reals[0] if reals else None)
                    or next((r for r in grp if r["kind"] == "target"), grp[0]))
            if reals:
                venue = home if any(r["region_name"] == home for r in reals) else reals[0]["region_name"]
            elif pick["kind"] == "target":
                venue = pick["target"]
            else:
                venue = "Downrange (unspecified)"
            ids = {r["event_id"] for r in grp}
            types = [r.get("event_types") for r in grp]
            ao_real = next((r for r in reals if r["aokey"]), None)
            posts.append(dict(
                user_id=int(uid), date=day, event_ids=sorted(int(x) for x in ids),
                event_id=int(pick["event_id"]),
                ao=(ao_real["ao_name"] if ao_real else (pick["ao_name"] or "No AO")),
                aokey=(ao_real["aokey"] if ao_real else ""),
                event_name=str(pick["event_name"] or ""), venue=venue,
                is_q=any(flag(r["q_ind"]) or flag(r["coq_ind"]) for r in grp),
                workout=not all(str(t).lower() in non_workout for t in types),
                types=", ".join(sorted({str(t) for t in types if not pd.isna(t)})),
                convergence=any(flag(r["convergence_ind"]) or has(r.get("event_tags"), "convergence") for r in grp),
                csaup_tag=any(has(r.get("event_types"), "csaup") or has(r.get("event_tags"), "csaup") for r in grp),
                merged=len(grp),
            ))
    return posts


# ---------------------------------------------------------------- scoring
def score(df, cfg, designations, subs, pax_admin=None):
    P = cfg["points"]; home = cfg["home_region"]; year = int(cfg["year"])
    df = df.copy()
    df["start_date"] = pd.to_datetime(df["start_date"]).dt.strftime("%Y-%m-%d")
    df = df[~df["f3_name"].isin(cfg.get("ignore_pax", []))]
    df_all = df
    df = df[df["start_date"].str[:4] == str(year)]
    people = (df.sort_values("start_date")
                .groupby("user_id").agg(name=("f3_name", "last"), home=("home_region_name", "last")))
    posts = build_posts(df, cfg, designations)
    D = {k: v for k, v in designations.items()}

    ledger = defaultdict(list)          # uid -> [date, category, points, note]
    by_user = defaultdict(list)
    for p in posts:
        is_home = people.loc[p["user_id"], "home"] == home
        if not is_home and cfg.get("visitors_carpex_events_only", True) and p["venue"] != home:
            continue
        p["is_home"] = is_home
        by_user[p["user_id"]].append(p)

    for uid, ps in by_user.items():
        ps.sort(key=lambda p: (p["date"], p["event_id"]))
        seen_ao = set(); n_posts = 0; tier_paid = 0
        for p in ps:
            ev = set(p["event_ids"])
            where = f'{p["ao"]}' + ("" if p["venue"] == home else f' · {p["venue"]}')
            label = f'{where} — {p["event_name"]}'.strip(" —")
            if p["workout"]:
                n_posts += 1
                if p["is_q"]:
                    ledger[uid].append([p["date"], "q", P["q"], label])
                    if P["q_outside_bonus"] and p["is_home"] and p["venue"] != home:
                        ledger[uid].append([p["date"], "q_outside", P["q_outside_bonus"], label])
                else:
                    ledger[uid].append([p["date"], "post", P["post"], label])
                # milestones
                tiers = {int(k): v for k, v in cfg["milestones"]["tiers"].items()}
                if n_posts in tiers:
                    val = tiers[n_posts]
                    add = val - tier_paid if cfg["milestones"]["mode"] == "highest" else val
                    tier_paid = val if cfg["milestones"]["mode"] == "highest" else tier_paid + val
                    ledger[uid].append([p["date"], "milestone", add, f"{n_posts} posts"])
            if p["aokey"] and p["aokey"] not in seen_ao:
                seen_ao.add(p["aokey"])
                ledger[uid].append([p["date"], "new_ao", P["new_ao"], f'First post at {p["ao"]}'])
            csaup = (cfg["auto_detect"]["csaup"] and p["csaup_tag"]) or ev & D.get("csaup", set())
            conv = (cfg["auto_detect"]["convergence"] and p["convergence"]) or ev & D.get("convergence", set())
            if csaup:
                ledger[uid].append([p["date"], "csaup", P["csaup"], label])
            elif conv:
                ledger[uid].append([p["date"], "convergence", P["convergence"], label])

    # ------------- 6-packs: 6+ posts in one Monday-Sunday week
    if P.get("six_pack"):
        for uid, ps in by_user.items():
            weeks = defaultdict(list)
            for p in ps:
                if p["workout"]:
                    d0 = date.fromisoformat(p["date"])
                    weeks[d0 - timedelta(days=d0.weekday())].append(p["date"])
            for monday, ds in sorted(weeks.items()):
                if len(ds) >= 6:
                    ds.sort()
                    ledger[uid].append([ds[5], "six_pack", P["six_pack"],
                                        f"6-pack: {len(ds)} posts, week of {monday.strftime('%b')} {monday.day}"])

    # ------------- monthly challenges (data rules)
    done = {}  # (uid, month) -> (date, how)
    for uid, ps in by_user.items():
        wk = [p for p in ps if p["workout"]]
        for m, ch in cfg["monthly_challenges"].items():
            m = int(m)
            if not ch.get("auto"):
                continue
            mp = [p for p in wk if int(p["date"][5:7]) == m]
            met_dates = []
            for r in ch["auto"]:
                d = None
                if r["rule"] == "min_posts" and len(mp) >= r["n"]:
                    d = mp[r["n"] - 1]["date"]
                elif r["rule"] == "min_posts_of_types":
                    tt = {t.lower() for t in r["types"]}
                    q = [p for p in mp if any(t.strip().lower() in tt for t in p["types"].split(","))]
                    if len(q) >= r["n"]: d = q[r["n"] - 1]["date"]
                elif r["rule"] == "event_name_posts":
                    q = [p for p in mp if r["contains"].lower() in p["event_name"].lower()]
                    if len(q) >= r["n"]: d = q[r["n"] - 1]["date"]
                elif r["rule"] == "designated":
                    ids = D.get(r["designation"], set())
                    q = [p for p in mp if set(p["event_ids"]) & ids]
                    if q: d = q[0]["date"]
                elif r["rule"] == "streak":
                    days = sorted({date.fromisoformat(p["date"]) for p in mp})
                    run = 1
                    for a, b in zip(days, days[1:]):
                        run = run + 1 if (b - a).days == 1 else 1
                        if run >= r["days"]:
                            d = b.isoformat(); break
                    if r["days"] == 1 and days: d = days[0].isoformat()
                if d is None:
                    break
                met_dates.append(d)
            else:
                done[(uid, m)] = (max(met_dates), "data")

    # ------------- approved form submissions & adjustments
    name_to_ids = defaultdict(set)
    for uid, row in people.iterrows():
        name_to_ids[norm(row["name"])].add(int(uid))
    unmatched = []
    if not subs.empty:
        subs = subs.rename(columns=lambda c: re.sub(r"[^a-z0-9]+", "_", c.strip().lower()).strip("_"))
        subs = subs.rename(columns={"what_are_you_submitting": "type", "which_month": "month",
                                    "tell_us_what_you_did": "note", "f3name": "f3_name"})
        for _, s in subs.iterrows():
            if str(s.get("approved", "")).strip().lower() not in ("y", "yes", "true", "1"):
                continue
            uid = s.get("user_id")
            if pd.isna(uid) or str(uid).strip() == "":
                ids = name_to_ids.get(norm(s.get("f3_name")), set())
                if len(ids) != 1:
                    unmatched.append(str(s.get("f3_name"))); continue
                uid = next(iter(ids))
            uid = int(float(uid))
            typ = str(s.get("type", "")).strip().lower()
            day = parse_day(s.get("date"), s.get("timestamp"), year)
            note = "" if pd.isna(s.get("note")) else str(s.get("note"))
            pts = s.get("points")
            if typ.startswith("monthly"):
                m = parse_month(s.get("month"))
                if not m:
                    unmatched.append(f'{s.get("f3_name")} (month?)'); continue
                if (uid, m) not in done:
                    done[(uid, m)] = (day, "form")
            elif typ.startswith("csaup"):
                ledger[uid].append([day, "csaup", P["csaup"], note or "CSAUP (form)"])
            elif typ.startswith("des") or "epic" in typ:
                ledger[uid].append([day, "des", int(float(pts)) if not pd.isna(pts) else int(P.get("des", 250)), note or "Do Epic Shit"])
            else:
                ledger[uid].append([day, "adjustment", int(float(pts)), note or "Adjustment"])
            if uid not in people.index:
                people.loc[uid] = [s.get("f3_name"), ""]

    for (uid, m), (d, how) in done.items():
        ch = cfg["monthly_challenges"][m]
        ledger[uid].append([d, "challenge", P["monthly_challenge"],
                            f'{MONTHS[m]}: {ch["name"]}' + (" (form)" if how == "form" else "")])

    # ------------- admin: rename / hide PAX
    hidden = set()
    if pax_admin is not None and not pax_admin.empty:
        pa = pax_admin.rename(columns=lambda c: re.sub(r"[^a-z0-9]+", "_", c.strip().lower()).strip("_"))
        name_ids = defaultdict(set)
        for uid, row in people.iterrows():
            name_ids[norm(row["name"])].add(int(uid))
        for _, r in pa.iterrows():
            uid = r.get("user_id")
            if pd.isna(uid) or str(uid).strip() == "":
                ids = name_ids.get(norm(r.get("f3_name")), set())
                if len(ids) != 1:
                    unmatched.append(f'{r.get("f3_name")} (PAX tab)'); continue
                uid = next(iter(ids))
            uid = int(float(uid))
            if uid not in people.index:
                continue
            if str(r.get("hide", "")).strip().lower() in ("y", "yes", "true", "1", "x"):
                hidden.add(uid)
            dn = r.get("display_name")
            if not pd.isna(dn) and str(dn).strip():
                people.loc[uid, "name"] = str(dn).strip()
    for uid in hidden:
        ledger.pop(uid, None)
    done = {k: v for k, v in done.items() if k[0] not in hidden}

    # ------------- AO passport: every home-region AO with a workout this year
    not_ao = {a.lower() for a in cfg["not_real_aos"]} | {w.lower() for w in cfg["downrange"]["wildcard_aos"]}
    hr = df[(df["region_name"] == home) & df["ao_name"].fillna("").ne("")].copy()
    hr = hr[~hr["ao_name"].str.lower().isin(not_ao)
            & ~hr["ao_name"].str.lower().str.startswith(cfg["downrange"]["target_prefix"].lower())]
    hr["aokey"] = hr["ao_name"].map(norm)
    has_geo = {"location_latitude", "location_longitude"} <= set(hr.columns)
    passport_aos = []
    for key, g in hr.groupby("aokey"):
        ao = dict(key=key, name=g["ao_name"].mode().iat[0], events=int(g["event_id"].nunique()))
        if has_geo:
            lat, lon = g["location_latitude"].dropna(), g["location_longitude"].dropna()
            if len(lat) and len(lon):
                ao.update(lat=round(float(lat.median()), 5), lon=round(float(lon.median()), 5))
        if "location_name" in g and g["location_name"].notna().any():
            ao["place"] = str(g["location_name"].mode().iat[0])
        passport_aos.append(ao)
    passport_aos.sort(key=lambda a: a["name"].lower())
    pkeys = {a["key"] for a in passport_aos}
    passport = defaultdict(dict)
    for uid, ps in by_user.items():
        for p in ps:  # already in date order
            if p["aokey"] in pkeys and p["aokey"] not in passport[uid]:
                passport[uid][p["aokey"]] = p["date"]

    excl = {norm(x) for x in cfg.get("all_aos_exclude", [])}
    required = pkeys - excl
    if P.get("all_carpex_aos") and required:
        for uid, got in passport.items():
            if uid in hidden or not required <= set(got):
                continue
            ledger[uid].append([max(got[k] for k in required), "all_aos", P["all_carpex_aos"],
                                f"Posted at all {len(required)} Carpex AOs"])
    for a in passport_aos:
        a["required"] = a["key"] in required

    # ------------- Kotter watch (last post, from all history incl. prior year)
    K = cfg.get("kotter", {})
    seen = df_all[~df_all["excluded_from_stats"].map(flag)] if "excluded_from_stats" in df_all else df_all
    ref = date.fromisoformat(str(seen["start_date"].max()))
    window = (ref - timedelta(days=int(K.get("lookback_days", 60)))).isoformat()
    last_rows = seen.sort_values("start_date").groupby("user_id").tail(1).set_index("user_id")
    recent = seen[seen["start_date"] > window].groupby("user_id")["start_date"].nunique()
    kot = {}
    for uid, r in last_rows.iterrows():
        days = (ref - date.fromisoformat(r["start_date"])).days
        reg = int(recent.get(uid, 0)) >= int(K.get("regular_posts", 4))
        fl = None
        if reg and days > int(K.get("red_days", 15)):
            fl = "red"
        elif reg and days >= int(K.get("yellow_days", 7)):
            fl = "yellow"
        kot[int(uid)] = dict(last=r["start_date"], days=days, last_ao=str(r.get("ao_name") or ""), flag=fl)

    # ------------- assemble output
    cats = ["post", "q", "q_outside", "new_ao", "milestone", "six_pack", "all_aos", "convergence", "csaup", "challenge", "des", "adjustment"]
    pax = []
    for uid, rows in ledger.items():
        rows.sort(key=lambda r: r[0])
        bd = {c: 0 for c in cats}
        for r in rows: bd[r[1]] += r[2]
        ps = by_user.get(uid, [])
        pax.append(dict(
            id=int(uid), name=str(people.loc[uid, "name"]), home=str(people.loc[uid, "home"]),
            carpex=bool(people.loc[uid, "home"] == home),
            total=sum(bd.values()),
            posts=sum(1 for p in ps if p["workout"]),
            qs=sum(1 for p in ps if p["workout"] and p["is_q"]),
            aos=len({p["aokey"] for p in ps if p["aokey"]}),
            challenges=sorted(m for (u, m) in done if u == uid),
            passport=passport.get(uid, {}),
            last=kot.get(int(uid), {}).get("last"), days_since=kot.get(int(uid), {}).get("days"),
            last_ao=kot.get(int(uid), {}).get("last_ao"),
            flag=(kot.get(int(uid), {}).get("flag") if people.loc[uid, "home"] == home else None),
            breakdown=bd,
        ))
    pax.sort(key=lambda x: (-x["total"], x["name"]))

    monthly = []
    for m in range(1, 13):
        ch = cfg["monthly_challenges"][m]
        monthly.append(dict(month=m, name=ch["name"], desc=ch["desc"],
                            source="data + form" if ch.get("auto") else "form",
                            completers=sorted([u for (u, mm) in done if mm == m])))

    through = str(df["start_date"].max())
    return dict(
        generated=datetime.now(timezone.utc).isoformat(timespec="minutes"),
        year=year, through=through, region=home, points=P,
        form_url=str(cfg.get("form_url") or "").strip(),
        map_tiles=cfg.get("map_tiles") or {},
        milestones=cfg["milestones"], pax=pax, monthly=monthly, passport_aos=passport_aos,
        kotter=dict(ref=ref.isoformat(), **{k: K.get(k) for k in ("yellow_days", "red_days", "regular_posts", "lookback_days")}),
        ledger={str(k): v for k, v in ledger.items()},
        stats=dict(raw_rows=int(len(df)), posts_after_dedupe=len(posts),
                   events=int(df["event_id"].nunique()),
                   unmatched_submissions=unmatched),
    )


def parse_month(v):
    t = str(v or "").strip().lower()
    m = re.match(r"\d+", t)
    if m:
        return int(m.group()) if 1 <= int(m.group()) <= 12 else None
    for i, name in enumerate(MONTHS):
        if i and name.lower()[:3] in t:
            return i
    return None


def parse_day(d, ts, year):
    for v in (d, ts):
        if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == "":
            continue
        try:
            return pd.to_datetime(str(v)).strftime("%Y-%m-%d")
        except Exception:
            pass
    return f"{year}-12-31"


# Friendly labels people can pick in the sheet's dropdown -> internal names
DESIGNATION_ALIASES = {
    "12_days": "twelve_days", "12_days_of_christmas": "twelve_days", "twelve_days_of_christmas": "twelve_days",
    "timed_mile": "timed_mile", "mile": "timed_mile",
    "murph": "murph", "csaup": "csaup", "convergence": "convergence",
    "exclude": "exclude", "dont_count": "exclude", "include": "include", "count_anyway": "include",
}


def load_designations(admin):
    D = defaultdict(set)
    if not admin.empty:
        admin = admin.rename(columns=lambda c: c.strip().lower().replace(" ", "_"))
        for _, r in admin.iterrows():
            if pd.isna(r.get("event_id")) or pd.isna(r.get("designation")):
                continue
            key = re.sub(r"[^a-z0-9]+", "_", str(r["designation"]).strip().lower()).strip("_")
            key = DESIGNATION_ALIASES.get(key, key)
            D[key].add(int(float(r["event_id"])))
    return D


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "scoring" / "config.yaml"))
    ap.add_argument("--attendance", help="CSV export of query.sql")
    ap.add_argument("--bigquery", action="store_true", help="query BigQuery directly")
    ap.add_argument("--table-prefix", default="", help="e.g. myproject.mydataset")
    ap.add_argument("--admin-events", default="", help="CSV path or published Sheet CSV URL")
    ap.add_argument("--submissions", default="", help="CSV path or published Sheet CSV URL")
    ap.add_argument("--pax-admin", default="", help="CSV path or published Sheet CSV URL (rename / hide PAX)")
    ap.add_argument("--year", type=int)
    ap.add_argument("--out", default=str(ROOT / "site" / "data" / "leaderboard.json"))
    args = ap.parse_args()

    cfg = yaml.safe_load(open(args.config))
    if args.year: cfg["year"] = args.year
    df = load_attendance(args, cfg)
    out = score(df, cfg, load_designations(read_table(args.admin_events)), read_table(args.submissions),
                read_table(args.pax_admin))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    json.dump(out, open(args.out, "w"), separators=(",", ":"))
    s = out["stats"]
    print(f'{len(out["pax"])} PAX scored · {s["raw_rows"]} rows -> {s["posts_after_dedupe"]} posts · wrote {args.out}')
    if s["unmatched_submissions"]:
        print("Could not match these form names (add a user_id in the sheet):", s["unmatched_submissions"])


if __name__ == "__main__":
    main()
