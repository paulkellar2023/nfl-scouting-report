import numpy as np
import pandas as pd

from .config import BG_HEX
from .teams_meta import espn_logo


def _rgb(h):
    h = h.lstrip("#")
    return [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]


def _lum(h):
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in _rgb(h)]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _contrast(a, b):
    la, lb = sorted([_lum(a), _lum(b)], reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _mix_white(h, t):
    r = [x + (1 - x) * t for x in _rgb(h)]
    return "#" + "".join(f"{int(round(v * 255)):02X}" for v in r)


def accent(c1, c2):
    cands = [c for c in (c1, c2) if isinstance(c, str) and c.startswith("#") and len(c) == 7]
    best = max(cands, key=lambda c: _contrast(c, BG_HEX)) if cands else "#BBBBBB"
    t = 0.0
    while _contrast(_mix_white(best, t), BG_HEX) < 4.5 and t < 1:
        t += 0.05
    return _mix_white(best, t)


def alts(*colors):
    """Every team color made legible on the dark background, in team order, near-duplicates removed.
    The front end picks one per matchup so the two teams never share a similar color."""
    out = []
    for c in colors:
        if isinstance(c, str) and c.startswith("#") and len(c) == 7:
            v = accent(c, None)
            if all(_dist(v, o) > 40 for o in out):
                out.append(v)
    for n in ("#E8E8E8", "#9AA3AD"):
        if all(_dist(n, o) > 40 for o in out):
            out.append(n)
    return out


def _dist(c1, c2):
    """Perceptual-ish RGB distance ("redmean")."""
    r1, g1, b1 = (int(c1[i:i + 2], 16) for i in (1, 3, 5))
    r2, g2, b2 = (int(c2[i:i + 2], 16) for i in (1, 3, 5))
    rm = (r1 + r2) / 2
    return ((2 + rm / 256) * (r1 - r2) ** 2 + 4 * (g1 - g2) ** 2 + (2 + (255 - rm) / 256) * (b1 - b2) ** 2) ** 0.5


def _hsv(c):
    import colorsys
    return colorsys.rgb_to_hsv(*(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)))


def clash(c1, c2, min_dist=120, min_hue=35):
    """True when two colors read as the same: close in RGB, or the same hue family (gold vs. yellow) with both saturated."""
    if _dist(c1, c2) < min_dist:
        return True
    (h1, s1, v1), (h2, s2, v2) = _hsv(c1), _hsv(c2)
    dh = abs(h1 - h2) * 360
    return min(dh, 360 - dh) < min_hue and min(s1, s2) > 0.35 and min(v1, v2) > 0.25


def pair(acc_a, alts_a, acc_h):
    """Home keeps its accent; the away team takes its first color that does not clash with it."""
    for c in [acc_a] + list(alts_a or []):
        if not clash(c, acc_h):
            return c
    return "#E8E8E8"


def possessive(name):
    return name + ("'" if name.endswith("s") else "'s")


def team_meta(teams_df, active):
    out = {}
    t = teams_df.drop_duplicates("team_abbr").set_index("team_abbr")
    for ab in active:
        r = t.loc[ab]
        city = r["team_name"].replace(r["team_nick"], "").strip()
        plural = city in ("Los Angeles", "New York", "")
        label = f"the {r['team_nick']}" if plural else city
        out[ab] = {"abbr": ab, "name": r["team_name"], "nick": r["team_nick"], "label": label, "plural": plural,
                   "conf": r.get("team_conf"), "division": r.get("team_division"),
                   "color": r.get("team_color"), "accent": accent(r.get("team_color"), r.get("team_color2")),
                   "alts": alts(*(r.get(c) for c in ("team_color", "team_color2", "team_color3", "team_color4"))),
                   "logo_url": r.get("team_logo_espn") if isinstance(r.get("team_logo_espn"), str) else espn_logo(ab), "logo": f"assets/logos/{ab}.png"}
    return out


def current_teams(rosters):
    """{gsis_id or pfr_id: team} from the latest roster, so traded players show with their new team."""
    if rosters is None or not len(rosters) or "team" not in rosters.columns:
        return {}
    r = rosters.copy()
    if "week" in r.columns:
        r = r.sort_values("week")
    cur = {}
    for col in ("gsis_id", "pfr_id"):
        if col in r.columns:
            x = r.dropna(subset=[col]).drop_duplicates(col, keep="last")
            cur.update({k: v for k, v in zip(x[col], x["team"]) if isinstance(v, str) and v})
    return cur


def retag(df, cur):
    """Replace a player table's team column (index = player id) with the current roster team."""
    if df is not None and len(df) and "team" in df.columns and cur:
        df["team"] = df.index.to_series().map(cur).fillna(df["team"])
    return df


def out_players(injuries, rosters, season, week):
    """{player id or name: reason} for players who should get no card: not active on the roster (injured reserve,
    PUP, suspended, released), Out or Doubtful on this week's injury report, or Out last week and still on this
    week's report with no game status yet. Before this week's report is out, last week's Out and Doubtful count."""
    out = {}
    if injuries is not None and len(injuries) and {"week", "report_status", "gsis_id"} <= set(injuries.columns):
        i = injuries[injuries["season"] == season] if "season" in injuries.columns else injuries
        last = i[i["week"] < week]["week"].max()
        now = i[i["week"] == week].drop_duplicates("gsis_id", keep="last").set_index("gsis_id")["report_status"]
        was = i[i["week"] == last].drop_duplicates("gsis_id", keep="last").set_index("gsis_id")["report_status"]
        if not len(now):  # this week's report is not out yet: keep last week's Out and Doubtful players off the cards
            out.update({pid: f"{st} in week {last}, no report yet" for pid, st in was.items() if st in ("Out", "Doubtful")})
        for pid, st in now.items():
            if st in ("Out", "Doubtful"):
                out[pid] = st
            elif (not isinstance(st, str) or not st) and was.get(pid) == "Out":
                out[pid] = "Out last week, still on the report"
    if rosters is not None and len(rosters) and {"gsis_id", "status"} <= set(rosters.columns):
        r = rosters.dropna(subset=["gsis_id"]).drop_duplicates("gsis_id", keep="last")
        out.update({k: f"roster status {v}" for k, v in zip(r["gsis_id"], r["status"]) if isinstance(v, str) and v != "ACT"})
        alias = {}
        for col in ("pfr_id", "full_name"):
            if col in r.columns:
                alias.update({a: out[k] for k, a in zip(r["gsis_id"], r[col]) if k in out and isinstance(a, str) and a})
        out.update(alias)
    return out


def bench_players(snaps, rosters, season, week, qbs=None, floor=0.25):
    """{player id or name: reason} for players with little playing time: under `floor` of their side's snaps
    (offense or defense; special teams for K and P) on average over their team's last 3 games, games they
    sat out counting as 0. With qbs (team: starting QB id), every other QB on a roster is a backup too."""
    bench = {}
    if snaps is not None and len(snaps) and {"week", "team", "pfr_player_id"} <= set(snaps.columns):
        d = snaps[(snaps["season"] == season) if "season" in snaps.columns else slice(None)]
        d = d[d["week"] < week].copy()
        pct = lambda c: pd.to_numeric(d[c], errors="coerce").fillna(0) if c in d.columns else 0
        d["pct"] = np.maximum(pct("offense_pct"), pct("defense_pct"))
        if "position" in d.columns:
            d["pct"] = np.where(d["position"].isin(["K", "P"]), pct("st_pct"), d["pct"])
        d["pct"] = np.where(d["pct"] > 1.5, d["pct"] / 100, d["pct"])
        last3 = {t: sorted(g.unique())[-3:] for t, g in d.groupby("team")["week"]}
        d = d.sort_values("week")
        for pid, g in d.groupby("pfr_player_id"):
            wks = last3.get(g["team"].iloc[-1], [])
            share = g[g["week"].isin(wks)]["pct"].sum() / max(len(wks), 1)
            if share < floor:
                bench[pid] = f"{share:.0%} of snaps in his team's last {len(wks)} games"
    if rosters is not None and len(rosters) and "gsis_id" in rosters.columns:
        r = rosters.dropna(subset=["gsis_id"]).drop_duplicates("gsis_id", keep="last")
        if qbs and "position" in r.columns:
            start = set(qbs.values())
            tm = r["team"] if "team" in r.columns else pd.Series([None] * len(r))
            bench.update({k: "backup QB" for k, p, t in zip(r["gsis_id"], r["position"], tm)
                          if p == "QB" and t in qbs and k not in start})
        if "pfr_id" in r.columns:  # snap counts use pfr ids, cards mostly use gsis ids
            bench.update({g: bench[p] for g, p in zip(r["gsis_id"], r["pfr_id"]) if p in bench and g not in bench})
        nm = "full_name" if "full_name" in r.columns else None
        if nm:
            bench.update({n: bench[k] for k, n in zip(r["gsis_id"], r[nm]) if k in bench and isinstance(n, str)})
    return bench


def depth_qb1(depth):
    """{team: gsis_id of QB1} from the latest depth chart snapshot. Handles the pre-2025 and 2025+ formats."""
    if depth is None or not len(depth) or "gsis_id" not in depth.columns:
        return {}
    pick = lambda *cs: next((c for c in cs if c in depth.columns), None)
    team, pos, rank, when = pick("team", "club_code"), pick("pos_abb", "depth_position", "position"), \
        pick("pos_rank", "depth_team"), pick("dt", "week")
    if not (team and pos and rank):
        return {}
    d = depth[depth[pos] == "QB"].dropna(subset=["gsis_id"])
    if when:
        d = d[d[when] == d.groupby(team)[when].transform("max")]
    d = d[pd.to_numeric(d[rank], errors="coerce") == 1]
    return d.drop_duplicates(team, keep="last").set_index(team)["gsis_id"].to_dict()


def depth_bench(depth):
    """{gsis_id (and name): reason} for players on their team's latest depth chart who are not a starter
    (rank 1) at any position slot. Return-man and holder slots do not count as starts."""
    if depth is None or not len(depth) or "gsis_id" not in depth.columns:
        return {}
    pick = lambda *cs: next((c for c in cs if c in depth.columns), None)
    team, pos, rank, when = pick("team", "club_code"), pick("pos_abb", "depth_position", "position"), \
        pick("pos_rank", "depth_team"), pick("dt", "week")
    name = pick("player_name", "full_name")
    if not (team and pos and rank):
        return {}
    d = depth.dropna(subset=["gsis_id"])
    if when:
        d = d[d[when] == d.groupby(team)[when].transform("max")]
    d = d[~d[pos].isin(["KR", "PR", "H"])].assign(r=lambda x: pd.to_numeric(x[rank], errors="coerce"))
    best = d.groupby("gsis_id").agg(r=("r", "min"), pos=(pos, "first"), nm=(name, "first") if name else (pos, "first"))
    bench, start_names = {}, set(best.loc[best["r"] == 1, "nm"])
    for k, row in best[best["r"] > 1].iterrows():
        why = f"depth chart {row['pos']}{int(row['r'])}, not a projected starter"
        bench[k] = why
        if name and isinstance(row["nm"], str) and row["nm"] not in start_names:  # skip names a starter shares
            bench.setdefault(row["nm"], why)
    return bench


def player_context(plays, rosters, sched, target_week, out=None, depth=None):
    names, heads = {}, {}
    cur = current_teams(rosters)
    out = out or {}

    def here(df, col):  # drop plays of players who have since left that team, and injured players
        if cur:
            df = df[df[col].map(cur).fillna(df["posteam"]) == df["posteam"]]
        return df[~df[col].isin(set(out))] if out else df
    for c_id, c_nm in [("passer_player_id", "passer_player_name"), ("rusher_player_id", "rusher_player_name"),
                       ("receiver_player_id", "receiver_player_name")]:
        s = plays[[c_id, c_nm]].dropna().drop_duplicates(c_id)
        names.update(dict(zip(s[c_id], s[c_nm])))
    if rosters is not None and len(rosters) and "gsis_id" in rosters.columns:
        r = rosters.dropna(subset=["gsis_id"]).drop_duplicates("gsis_id", keep="last")
        nm = "full_name" if "full_name" in r.columns else "display_name"
        names.update({k: v for k, v in zip(r["gsis_id"], r[nm]) if isinstance(v, str)})
        if "headshot_url" in r.columns:
            heads = {k: v for k, v in zip(r["gsis_id"], r["headshot_url"]) if isinstance(v, str) and v}

    last_wk = plays.groupby("posteam")["week"].max()
    recent = plays[plays["week"] == plays["posteam"].map(last_wk)]
    qb_last = here(recent[recent["dropback"] & recent["qb_id"].notna()], "qb_id").groupby(["posteam", "qb_id"]).size()
    starters = qb_last.reset_index().sort_values(0).groupby("posteam").tail(1).set_index("posteam")["qb_id"].to_dict()
    for t, q in depth_qb1(depth).items():  # depth chart QB1 beats last game's starter; the schedule's QB beats both
        if q not in out:
            starters[t] = q
    tw = sched[(sched["week"] == target_week)]
    for col_t, col_q in [("home_team", "home_qb_id"), ("away_team", "away_qb_id")]:
        if col_q in tw.columns:
            for t, q in zip(tw[col_t], tw[col_q]):
                if isinstance(q, str) and q and q not in out:
                    starters[t] = q

    w3 = plays[plays["week"] >= plays["posteam"].map(last_wk) - 2]
    rb = here(w3[w3["designed_run"] & w3["rusher_player_id"].notna()], "rusher_player_id")
    rb = rb[~rb["rusher_player_id"].isin(set(starters.values()))]
    lead_rb = rb.groupby(["posteam", "rusher_player_id"])["w"].sum().reset_index().sort_values("w") \
        .groupby("posteam").tail(1).set_index("posteam")["rusher_player_id"].to_dict()
    tg = here(plays[plays["attempt"] & plays["receiver_player_id"].notna()], "receiver_player_id")
    tg = tg.groupby(["posteam", "receiver_player_id"])["w"].sum().reset_index().sort_values("w", ascending=False)
    top_tgt = tg.groupby("posteam").head(2).groupby("posteam")["receiver_player_id"].apply(list).to_dict()
    p_team = pd.concat([
        plays[["passer_player_id", "posteam", "week"]].rename(columns={"passer_player_id": "pid"}),
        plays[["rusher_player_id", "posteam", "week"]].rename(columns={"rusher_player_id": "pid"}),
        plays[["receiver_player_id", "posteam", "week"]].rename(columns={"receiver_player_id": "pid"}),
    ]).dropna().sort_values("week").drop_duplicates("pid", keep="last").set_index("pid")["posteam"].to_dict()
    moved = {k: (v, cur[k]) for k, v in p_team.items() if cur.get(k, v) != v}
    p_team.update(cur)
    return {"names": names, "heads": heads, "qb": starters, "rb": lead_rb, "tgt": top_tgt, "team": p_team, "cur": cur,
            "moved": moved, "out": out}


def short_name(full):
    if not isinstance(full, str):
        return "?"
    parts = full.replace(".", ". ").split()
    return parts[-1] if parts else full
