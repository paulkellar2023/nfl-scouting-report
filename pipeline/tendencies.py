"""Play-type tendency matchups: where an offense throws (6 target zones) vs. how the defense holds up there,
and whether an offense leans pass or run vs. which one the defense is weaker against."""
import numpy as np
import pandas as pd

from . import health, stats as S
from .text import ordinal, possessive as poss, nth

SRC = "NFLVERSE PLAY-BY-PLAY"
ZONES = [(d, s) for d in ("deep", "short") for s in ("left", "middle", "right")]
ZNAME = {("short", "middle"): "short over the middle", ("short", "left"): "short to the left", ("short", "right"): "short to the right",
         ("deep", "middle"): "deep over the middle", ("deep", "left"): "deep to the left", ("deep", "right"): "deep to the right"}


def _z(s, t):
    s = s.dropna()
    return float((s[t] - s.mean()) / (s.std() or 1)) if t in s.index else np.nan


def _rk(s, t, high=True):
    s = s.dropna()
    return int((s > s[t]).sum() + 1) if high else int((s < s[t]).sum() + 1), len(s)


def tables(plays, tpls):
    out = {}
    if "pass_location" in plays.columns and "air_yards" in plays.columns:
        a = plays[plays["eff"] & plays["attempt"] & plays["pass_location"].isin(["left", "middle", "right"]) & plays["air_yards"].notna()].copy()
        if len(a) > 2000:
            a["depth"] = np.where(a["air_yards"] >= 10, "deep", "short")
            a["zone"] = a["depth"] + "|" + a["pass_location"]
            cnt = a.groupby(["posteam", "zone"]).size().unstack(fill_value=0)
            out["z_share"] = cnt.div(cnt.sum(axis=1), axis=0)
            out["z_lg"] = a["zone"].value_counts(normalize=True)
            dz = {}
            for z, g in a.groupby("zone"):
                dz[z] = S.eb(S.agg(g, "defteam", "epa"), 15)["value_s"]
            out["z_def"] = pd.DataFrame(dz)
            out["z_def_lg"] = a.groupby("zone")["epa"].mean()
    if {"receiver_player_id", "receiver_player_name", "complete_pass", "week"} <= set(plays.columns):
        r = plays[plays["eff"] & plays["attempt"] & plays["receiver_player_id"].notna()]
        if len(r) > 2000:
            # Top receiver = most recency-weighted targets. For the card's named player, only receivers targeted in the
            # team's last 2 games count (a proxy for injured, inactive or traded players; the injury report is not joined).
            wt = r.groupby(["posteam", "receiver_player_id"])["w"].sum().rename("n").reset_index()
            top = wt.sort_values("n", ascending=False).drop_duplicates("posteam").set_index("posteam")
            recent = r[r["week"] >= r["posteam"].map(r.groupby("posteam")["week"].apply(lambda s_: sorted(s_.unique())[-2:][0]))]
            act = wt.merge(recent[["posteam", "receiver_player_id"]].drop_duplicates(), on=["posteam", "receiver_player_id"])
            cur = act.sort_values("n", ascending=False).drop_duplicates("posteam").set_index("posteam")
            r = r.assign(top=r["receiver_player_id"].eq(r["posteam"].map(top["receiver_player_id"])).astype(float),
                         # EPA over that receiver's own average: a defense is not punished for facing elite receivers
                         epa_x=r["epa"] - r.groupby("receiver_player_id")["epa"].transform("mean"),
                         cur=r["receiver_player_id"].eq(r["posteam"].map(cur["receiver_player_id"])).astype(float))
            nm = r.drop_duplicates("receiver_player_id").set_index("receiver_player_id")["receiver_player_name"]
            out["wr1_def"] = S.eb(S.agg(r[r["top"] == 1], "defteam", "epa_x"), 30)["value_s"]
            out["wr1_other"] = S.eb(S.agg(r[r["top"] == 0], "defteam", "epa_x"), 60)["value_s"]
            out["wr1_catch"] = r[r["top"] == 1].groupby("defteam")["complete_pass"].mean()
            out["wr1_share"] = (r["cur"] * r["w"]).groupby(r["posteam"]).sum() / r["w"].groupby(r["posteam"]).sum()
            out["wr1_name"] = cur["receiver_player_id"].map(nm)
    try:
        out.update(_wind(plays))
    except Exception as e:  # wind split is optional: never fail the build
        health.warn(f"wind: pass split unavailable ({type(e).__name__}: {str(e)[:120]}); wind card skipped")
    tp = {t.id: t for t in tpls}
    nt = plays[plays["neutral"]]
    if "xpass" in nt.columns and nt["xpass"].notna().mean() > 0.5 and "pass_epa" in tp and "rush_epa" in tp:
        n2 = nt.assign(proe=nt["is_pass"] - nt["xpass"])
        out["proe"] = S.eb(S.agg(n2, "posteam", "proe"), 120)["value_s"]
        pa, ra = tp["pass_epa"].deff["value_s"], tp["rush_epa"].deff["value_s"]
        out["split"] = ((pa - pa.mean()) / pa.std() - (ra - ra.mean()) / ra.std()).dropna()
        out["pass_allowed"], out["rush_allowed"] = pa, ra
    return out


WIND_MPH, WIND_MIN_N = 15, 30


def _wind(plays):
    """Pass EPA per dropback by team in windy (15+ mph) vs. calm outdoor games, from the pbp wind and roof columns."""
    if not {"wind", "roof"} <= set(plays.columns):
        health.warn("wind: pbp has no wind or roof column; wind card skipped")
        return {}
    d = plays[plays["eff"] & plays["dropback"] & plays["epa"].notna()].copy()
    d["wind"] = pd.to_numeric(d["wind"], errors="coerce")
    d = d[d["wind"].notna() & d["roof"].astype(str).str.lower().isin(["outdoors", "open"])]
    if len(d) < 2000 or (d["wind"] >= WIND_MPH).sum() < 200:
        health.warn("wind: too few windy dropbacks; wind card skipped")
        return {}
    hi = S.eb(S.agg(d[d["wind"] >= WIND_MPH], "posteam", "epa"), WIND_MIN_N)
    lo = S.eb(S.agg(d[d["wind"] < WIND_MPH], "posteam", "epa"), WIND_MIN_N)
    drop = (lo["value_s"] - hi["value_s"]).dropna()
    if len(drop) < 8:
        return {}
    return {"wind_calm": lo["value_s"], "wind_windy": hi["value_s"], "wind_drop": drop,
            "wind_n": hi["n"], "wind_lg": (float(d[d["wind"] < WIND_MPH]["epa"].mean()), float(d[d["wind"] >= WIND_MPH]["epa"].mean()))}


def _card(cid, phase, owner, score, t1, t2, sub, chart, note):
    return {"id": cid, "kind": "team", "phase": phase, "owner": owner, "score": round(float(score), 3), "edge": round(float(score), 3),
            "t1": t1, "t2": t2, "sub": sub, "chart": chart, "source": SRC, "note": note}


def zone_card(X, a, b, M, game):
    if "z_share" not in X:
        return None
    sh, df_ = X["z_share"], X["z_def"]
    best = None
    for off, de in ((a, b), (b, a)):
        if off not in sh.index or de not in df_.index:
            continue
        for d, s in ZONES:
            z = f"{d}|{s}"
            if z not in sh.columns or z not in df_.columns:
                continue
            zs, zd = _z(sh[z], off), _z(df_[z], de)
            if np.isnan(zs) or np.isnan(zd) or zs < 0.6:
                continue
            sc = 0.45 * (zs + abs(zd))
            if best is None or sc > best[0]:
                best = (sc, off, de, d, s, z, zd)
    if best is None:
        return None
    sc, off, de, d, s, z, zd = best
    A, B = M[off]["label"], M[de]["label"]
    r, n = _rk(sh[z], off)
    rd, nd = _rk(df_[z], de)
    share, allowed = float(sh.loc[off, z]), float(df_.loc[de, z])
    t1 = f"{A} throws {ZNAME[(d, s)]} on {round(100 * share)}% of passes, {nth(r, 'most')}."
    t2 = (f"{poss(B)} defense allows {allowed:+.2f} EPA per throw there, {nth(rd, 'worst')}." if zd > 0 else
          f"{poss(B)} defense is {nth(nd + 1 - rd, 'best')} there ({allowed:+.2f} EPA per throw).")
    cells = lambda tab, t, lg: [{"zone": f"{dd}|{ss}", "depth": dd, "side": ss, "v": round(float(tab.loc[t, f"{dd}|{ss}"]), 4) if f"{dd}|{ss}" in tab.columns else None,
                                 "lg": round(float(lg.get(f"{dd}|{ss}", np.nan)), 4)} for dd, ss in ZONES]
    return _card(f"zone:{off}", "zones", off if zd > 0 else de, sc, t1, t2,
                 f"Where {M[off]['nick']} passes go (share of throws) vs. {poss(M[de]['nick'])} EPA allowed by zone, {game['span']}. Deep = 10+ air yards.",
                 {"type": "zones", "hl": z,
                  "off": {"team": off, "label": f"{M[off]['nick']} targets".upper(), "fmt": "pct", "cells": cells(sh, off, X["z_lg"])},
                  "def": {"team": de, "label": f"{M[de]['nick']} defense: EPA allowed".upper(), "fmt": "epa", "cells": cells(df_, de, X["z_def_lg"])}},
                 "Left and right from the quarterback's view · garbage time removed · defense EPA shrunk to league mean")


def lean_card(X, a, b, M, game):
    if "proe" not in X:
        return None
    pr, sp = X["proe"], X["split"]
    best = None
    for off, de in ((a, b), (b, a)):
        zl, zsp = _z(pr, off), (float(sp[de]) if de in sp.index else np.nan)
        if np.isnan(zl) or np.isnan(zsp) or abs(zl) < 0.7 or abs(zsp) < 0.5:
            continue
        aligned = np.sign(zl) == np.sign(zsp)
        sc = (0.45 if aligned else 0.3) * (abs(zl) + abs(zsp))
        if best is None or sc > best[0]:
            best = (sc, off, de, zl, zsp, aligned)
    if best is None:
        return None
    sc, off, de, zl, zsp, aligned = best
    A, B = M[off]["label"], M[de]["label"]
    v = float(pr[off])
    r, n = _rk(pr, off, high=zl > 0)
    pa, ra = X["pass_allowed"].dropna(), X["rush_allowed"].dropna()
    pass_rank = int((pa < pa[de]).sum() + 1)  # 1 = fewest EPA allowed = best
    run_rank = int((ra < ra[de]).sum() + 1)
    pct = f"{'+' if v >= 0 else '−'}{abs(round(100 * v))}%"
    if zl > 0:
        t1 = f"{A} throws more than expected in neutral situations ({pct} pass rate over expected), {nth(r, 'most')}."
    else:
        t1 = f"{A} leans on the run ({pct} pass rate over expected), {nth(r, 'most run-heavy')}."
    if aligned:
        weak, strong, wr, sr = (("the pass", "the run", pass_rank, run_rank) if zsp > 0 else ("the run", "the pass", run_rank, pass_rank))
        t2 = f"{poss(B)} defense is weaker against {weak} ({ordinal(wr)}) than {strong} ({ordinal(sr)})."
    else:
        lean, lr = ("the pass", pass_rank) if zl > 0 else ("the run", run_rank)
        t2 = f"That plays into {poss(B)} strength: its defense ranks {ordinal(lr)} against {lean}."
    pts = lambda s: [{"team": t, "v": round(float(x), 4)} for t, x in s.dropna().items()]
    return _card(f"lean:{off}", "lean", off if aligned else de, sc, t1, t2,
                 f"Pass rate over expected (neutral situations) vs. how much worse each defense is against the pass than the run, {game['span']}.",
                 {"type": "strips", "rows": [
                     {"label": f"{M[off]['nick']} offense: pass rate over expected".upper(), "fmt": "pct_pm", "hl": off, "pts": pts(pr),
                      "left": "RUN-HEAVY", "right": "PASS-HEAVY"},
                     {"label": f"{M[de]['nick']} defense: weaker vs. pass or run".upper(), "fmt": "num1", "hl": de, "pts": pts(sp),
                      "left": "WEAKER VS. RUN", "right": "WEAKER VS. PASS"}]},
                 "Defense lean = pass-defense z-score minus run-defense z-score (opponent-adjusted EPA allowed)")


def wr1_card(X, a, b, M, game):
    if "wr1_def" not in X:
        return None
    d, sh, nm = X["wr1_def"].dropna(), X["wr1_share"], X["wr1_name"]
    best = None
    for off, de in ((a, b), (b, a)):
        zd = _z(d, de)
        if np.isnan(zd) or abs(zd) < 0.7 or off not in nm.index or pd.isna(nm[off]):
            continue
        sc = 0.5 * abs(zd)
        if best is None or sc > best[0]:
            best = (sc, off, de, zd)
    if best is None:
        return None
    sc, off, de, zd = best
    A, B = M[off]["label"], M[de]["label"]
    r, _ = _rk(d, de, high=zd > 0)
    catch = float(X["wr1_catch"][de])
    t1 = (f"{poss(B)} defense gives top receivers {d[de]:+.2f} EPA per target more than their average, {nth(r, 'worst')}."
          if zd > 0 else f"{poss(B)} defense holds top receivers {abs(d[de]):.2f} EPA per target below their average, {nth(r, 'best')}.")
    t2 = f"{A} feeds {nm[off]} {round(100 * float(sh[off]))}% of its targets."
    pts = lambda s: [{"team": t, "v": round(float(x), 4)} for t, x in s.dropna().items()]
    return _card(f"wr1:{off}", "wr1", off if zd > 0 else de, sc, t1, t2,
                 f"EPA per target each defense allows above or below the receiver's own average: to opposing top receivers (filled) and to all other targets (open), {game['span']}.",
                 {"type": "dumbbell", "fmt": "epa", "hl": de, "la": "VS. TOP RECEIVERS", "lb": "VS. ALL OTHER TARGETS",
                  "rows": [{"team": t, "a": round(float(v), 4), "b": round(float(X["wr1_other"][t]), 4)}
                           for t, v in d.items() if t in X["wr1_other"].index]},
                 f"EPA over each receiver's own average (adjusts for facing elite receivers) · top receiver = most recency-weighted targets · catch rate allowed to top receivers {round(100 * catch)}% · garbage time removed · defense EPA shrunk to league mean")


def wind_card(X, a, b, M, game):
    if "wind_drop" not in X:
        return None
    dr = X["wind_drop"]
    best = None
    for t, o in ((a, b), (b, a)):
        z = _z(dr, t)
        if np.isnan(z) or abs(z) < 0.7:
            continue
        sc = abs(z)
        if best is None or sc > best[0]:
            best = (sc, t, o, z)
    if best is None:
        return None
    sc, t, o, z = best
    A, B = M[t]["label"], M[o]["label"]
    r, _ = _rk(dr, t, high=z > 0)
    calm_lg, windy_lg = X["wind_lg"]
    lgdrop = calm_lg - windy_lg
    v = float(dr[t])
    t1 = (f"Wind hurts {poss(A)} passing by {v:.2f} EPA per dropback, {nth(r, 'most')}." if z > 0 else
          f"Wind barely slows {poss(A)} passing ({-v:+.2f} EPA per dropback), {nth(r, 'least')}.")
    t2 = f"The league loses {lgdrop:.2f} per dropback in 15+ mph games. {B} is up next."
    return _card(f"wind:{t}", "wind", t, sc, t1, t2,
                 f"Pass EPA per dropback in calm games (filled) vs. 15+ mph games (open), outdoor games only, {game['span']}.",
                 {"type": "dumbbell", "fmt": "epa", "hl": t, "la": "CALM (UNDER 15 MPH)", "lb": "WINDY (15+ MPH)",
                  "ll": "\u2190 WORSE PASSING", "lr": "BETTER PASSING \u2192",
                  "rows": [{"team": k, "a": round(float(X["wind_calm"][k]), 4), "b": round(float(X["wind_windy"][k]), 4)}
                           for k in dr.index]},
                 f"Garbage time removed · dropbacks incl. sacks and scrambles · both values shrunk to league mean · at least {WIND_MIN_N} windy dropbacks · {int(X['wind_n'].get(t, 0))} for this team")
