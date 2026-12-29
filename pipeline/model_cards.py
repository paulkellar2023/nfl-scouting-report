"""Cards for the Model tab: our number vs. the market, factor contributions (exact linear SHAP),
margin distribution, injuries, unit ratings, and the model's backtest record."""
from collections import Counter

import numpy as np
from scipy.stats import norm

from .text import fmt, possessive as poss

SRC = "NFLVERSE PLAY-BY-PLAY · INJURIES · SNAP COUNTS · SCHEDULES (LINES)"


def _fav(p_home, h, a):
    return (h, p_home) if p_home >= 0.5 else (a, 1 - p_home)


def _line(m, h, a):
    t = h if m >= 0 else a
    return f"{t} -{abs(round(m * 2) / 2):g}"


def _card(cid, owner, t1, t2, sub, chart, note, score=1.0):
    return {"id": f"model_{cid}", "kind": "model", "phase": "model", "owner": owner, "score": score,
            "t1": t1, "t2": t2, "sub": sub, "chart": chart, "source": SRC, "note": note}


def build(mp, meta, M, names, elo=None):
    h, a = mp["home"], mp["away"]
    H, A = M[h]["label"], M[a]["label"]
    lab = {h: H, a: A}
    ph, m = mp["p_home"], mp["margin"]
    pm = mp["market"]["p_home"]
    fav, pf = _fav(ph, h, a)
    cards = []

    if pm is not None:
        gap = ph - pm
        side = h if gap > 0 else a
        if abs(gap) < 0.03:
            t1, t2 = "The model agrees with the market.", f"{lab[fav]} {fmt(pf, 'pct')} to win."
        else:
            t1 = f"The model likes {lab[side]} more than the market."
            t2 = f"{fmt(ph if side == h else 1 - ph, 'pct')} model vs. {fmt(pm if side == h else 1 - pm, 'pct')} market."
        cards.append(_card("market", side if abs(gap) >= 0.03 else fav, t1, t2,
                           f"Win probability. Market = {'vig-free moneyline' if mp['market']['source'] == 'moneyline' else 'spread converted to probability'} at build time.",
                           {"type": "probbars", "home": h, "away": a,
                            "rows": [{"label": "MODEL", "p": ph}, {"label": "MARKET", "p": pm}] + ([{"label": "ELO", "p": elo["p_home"]}] if elo else [])},
                           "Not betting advice · market line at build time"))

    items = sorted([c for c in mp["contribs"] if abs(c["pts"]) >= 0.05], key=lambda c: -abs(c["pts"]))
    if items:
        top = items[0]
        tt = h if top["pts"] > 0 else a
        cards.append(_card("shap", tt, f"{top['label']} drives the number.",
                           f"{abs(top['pts']):.1f} points toward {lab[tt]}.",
                           f"Each factor's push on the projected margin, in points. Positive = toward {H}. Sum = {_line(m, h, a)}.",
                           {"type": "waterfall", "home": h, "away": a, "items": items, "total": m},
                           "Linear model, so contributions are exact SHAP values · vs. an average matchup"))

    elo_card = None
    if elo and (elo["hist"].get(h) or elo["hist"].get(a)):
        ef, epf = _fav(elo["p_home"], h, a)
        hi = max((h, a), key=lambda t: elo["now"][t])
        elo_card = _card("elo", ef, f"Elo makes {lab[ef]} a {fmt(epf, 'pct')} favorite.",
                         f"{lab[hi]} {elo['now'][hi]:.0f} vs. {lab[a if hi == h else h]} {elo['now'][a if hi == h else h]:.0f} (average 1505).",
                         "Elo rating after each game this season. Elo uses only scores, so it is a check on the model.",
                         {"type": "elotrend", "series": [{"team": t, "pts": elo["hist"].get(t, [])} for t in (a, h)]},
                         "538-style Elo: K=20, home field 48 points, margin-of-victory multiplier, one third back to the mean each season")

    spread = mp["market"]["spread"]
    t2 = f"Market: {_line(spread, h, a)}." if spread is not None else "No market spread yet."
    if spread is not None and abs(spread - m) >= 1.5:
        t2 = f"Market: {_line(spread, h, a)}, a {abs(spread - m):.1f}-point gap."
    cards.append(_card("dist", fav, f"Model fair line: {_line(m, h, a)}.", t2,
                       f"Distribution of {H}'s margin. Shaded area = {H} win ({fmt(ph, 'pct')}).",
                       {"type": "dist", "home": h, "away": a, "mu": m, "sigma": mp["sigma"], "market": spread},
                       f"Normal margin, sigma = {mp['sigma']:.1f} points (fit by log loss)"))
    if elo_card:
        cards.append(elo_card)

    if meta.get("injuries_available") and not mp.get("projected") and any(mp["injuries"].get(t) for t in (h, a)):
        inj = mp["injuries"]
        load = {t: sum(r["weight"] for r in inj.get(t, [])) for t in (h, a)}
        worse = max((h, a), key=lambda t: load[t])
        pts = mp["inj_pts"]["off"] + mp["inj_pts"]["def"]
        if load[worse] < 0.5:
            t1, t2 = "Both teams are close to full strength.", "Injuries barely move the number."
        else:
            t1 = f"{lab[worse]} is missing {load[worse]:.1f} starters' worth of snaps."
            t2 = f"Injuries move the line {abs(pts):.1f} points toward {lab[h if pts > 0 else a]}."
        cards.append(_card("injuries", h if worse == a else a, t1, t2,
                           "Players listed Out, Doubtful or Questionable, weighted by recent snap share. QBs are in the QB factor.",
                           {"type": "injuries", "home": h, "away": a,
                            "teams": [{"team": t, "rows": inj.get(t, [])[:8]} for t in (a, h)]},
                           "Weight = snap share (last 4 games) x status (Out 1.0, Doubtful 0.85, Questionable 0.25)"))

    r = mp["ratings"]
    mu = r.get("mu", {"pass": 0, "rush": 0})
    rows = []
    for key, unit, sign in (("off_pass", "pass", 1), ("off_rush", "rush", 1), ("def_pass", "pass", -1), ("def_rush", "rush", -1)):
        rows.append({"label": {"off_pass": "PASS OFFENSE", "off_rush": "RUSH OFFENSE", "def_pass": "PASS DEFENSE",
                               "def_rush": "RUSH DEFENSE"}[key],
                     h: round(sign * (r[h][key] - mu[unit]), 4), a: round(sign * (r[a][key] - mu[unit]), 4)})
    best = max(rows, key=lambda x: abs(x[h] - x[a]))
    bt = h if best[h] > best[a] else a
    qh, qa = mp["qb"][h], mp["qb"][a]
    cards.append(_card("units", bt, f"The biggest unit gap: {poss(lab[bt])} {best['label'].lower()}.",
                       f"{abs(best[h] - best[a]):.2f} EPA per play better than {poss(lab[a if bt == h else h])}.",
                       "Opponent-adjusted EPA per play vs. league average, the inputs to the model. Right = better.",
                       {"type": "units", "home": h, "away": a, "rows": rows,
                        "qb": [{"team": t, "name": names.get(q["id"], q["id"] or "Unknown"), "v": q["value"]} for t, q in ((a, qa), (h, qh))]},
                       "Recency-weighted, last season's plays at 35% weight"))

    rot = rotation_card(mp, meta, lab, fav, pf)
    if rot:
        cards.append(rot)
    return cards


def overall_card(meta, fav):
    bt_rows = meta.get("backtest") or []
    if bt_rows:
        n = sum(x["n"] for x in bt_rows)
        mb = sum(x["model_brier"] * x["n"] for x in bt_rows) / n
        kb = sum(x["mkt_brier"] * x["n"] for x in bt_rows) / n
        better = "beats" if mb < kb else "trails"
        return _card("record", fav, "How good is this model?",
                     f"It {better} the market: Brier {mb:.3f} vs. {kb:.3f}.",
                     f"Walk-forward backtest, {bt_rows[0]['season']}" + (f"-{bt_rows[-1]['season']}" if len(bt_rows) > 1 else "")
                     + f" ({n} games). Each season uses only earlier data.",
                     {"type": "calib", "pts": meta.get("calib", []), "seasons": bt_rows},
                     "Brier score: lower is better · market = closing line")


def summary(mp, M, elo_p=None):
    h, a = mp["home"], mp["away"]
    lab = {h: M[h]["label"], a: M[a]["label"]}
    fav, pf = _fav(mp["p_home"], h, a)
    s = f"Model: {lab[fav]} {fmt(pf, 'pct')} to win, fair line {_line(mp['margin'], h, a)}."
    pm = mp["market"]["p_home"]
    if pm is not None:
        mf, mpf = _fav(pm, h, a)
        s += f" Market: {lab[mf]} {fmt(mpf, 'pct')}."
    if elo_p is not None:
        ef, epf = _fav(elo_p, h, a)
        s += f" Elo: {lab[ef]} {fmt(epf, 'pct')}."
    items = sorted(mp["contribs"], key=lambda c: -abs(c["pts"]))
    if items and abs(items[0]["pts"]) >= 0.3:
        t = h if items[0]["pts"] > 0 else a
        s += f" The largest factor is {items[0]['label'].lower()}, worth {abs(items[0]['pts']):.1f} points toward {lab[t]}."
    return s


# ---------- the rotating 6th card: how much to trust this game's number ----------
ROT = Counter()
ORDER = ("split", "dog", "bias", "conf", "teamrec", "recent", "record")  # tie-break: the most game-specific first
BIAS_MIN, BIAS_K = 2.5, 6  # points per game to mention a team's bias; games of shrinkage toward zero
DOT = {"both": "Both right", "model": "Only the model", "market": "Only the market", "neither": "Both wrong"}


def reset_rotation():
    ROT.clear()


def rotation_card(mp, meta, lab, fav, pf):
    """One trust card per game, rotated: each game gets the eligible variant used least so far this week."""
    ctx = {"mp": mp, "meta": meta, "lab": lab, "fav": fav, "pf": pf, "h": mp["home"], "a": mp["away"],
           "bt": [g for g in meta.get("bt_games") or [] if g[1] is not None and g[1] == g[1]],
           "walk": [r for r in meta.get("season_walk") or [] if r.get("pm") is not None and r["margin"] != 0]}
    built = {}
    for v in ORDER:
        try:
            c = overall_card(meta, fav) if v == "record" else VARIANTS[v](ctx)
        except Exception:
            c = None
        if c:
            built[v] = c
    if not built:
        return None
    pool = [v for v in built if v != "record"] or list(built)  # the static overall card only when nothing else fits
    pick = min(pool, key=lambda v: (ROT[v], ORDER.index(v)))
    ROT[pick] += 1
    return built[pick]


def _right(p, y):
    return (p > 0.5) == (y == 1)


def _dots(ctx):
    """Both teams' games this season (walk-forward picks), who called each one right."""
    rows = []
    for t in (ctx["a"], ctx["h"]):
        g = []
        for r in ctx["walk"]:
            if t not in (r["home"], r["away"]):
                continue
            y = float(r["margin"] > 0)
            m, k = _right(r["p"], y), _right(r["pm"], y)
            opp = r["away"] if t == r["home"] else r["home"]
            res = "both" if m and k else "model" if m else "market" if k else "neither"
            g.append({"week": r["week"], "res": res, "tip": f"Wk {r['week']} vs {opp}: {DOT[res].lower()}"})
        rows.append({"team": t, "games": sorted(g, key=lambda x: x["week"])})
    return {"type": "pickdots", "rows": rows, "labels": DOT}


def _seasons(ctx):
    s = sorted({int(g[3]) for g in ctx["bt"]})
    return f"{s[0]}-{s[-1]}" if s else ""


def v_conf(ctx):
    q = ctx["pf"]
    for w in (0.025, 0.05):
        sub = [g for g in ctx["bt"] if abs(max(g[0], 1 - g[0]) - q) <= w]
        if len(sub) >= 60:
            break
    if len(sub) < 60:
        return None
    won = np.mean([(g[2] == 1) == (g[0] > 0.5) for g in sub])
    lo, hi = max(50, round(100 * (q - w))), min(99, round(100 * (q + w)))
    return _card("conf", ctx["fav"], f"When the model gives a team {lo}-{hi}%, that team has won {won:.0%} of the time.",
                 f"{ctx['lab'][ctx['fav']]} is at {q:.0%} here · {len(sub)} games, {_seasons(ctx)}.",
                 "Model favorites at this confidence in the walk-forward backtest (each season predicted only from earlier seasons).",
                 {"type": "calib", "pts": ctx["meta"].get("calib", []), "seasons": ctx["meta"].get("backtest") or [], "hl": round(q, 3)},
                 "Close to the dashed line = the model's percentages mean what they say")


def _side_rows(sub, home_side):
    """Expected (model, market) and actual win rate for the model's side in a set of backtest games."""
    pe = np.mean([g[0] if s else 1 - g[0] for g, s in zip(sub, home_side)])
    me = np.mean([g[1] if s else 1 - g[1] for g, s in zip(sub, home_side)])
    act = np.mean([g[2] == 1 if s else g[2] == 0 for g, s in zip(sub, home_side)])
    return pe, me, act


def v_split(ctx):
    mp = ctx["mp"]
    gap = mp["p_home"] - mp["market"]["p_home"]
    if abs(gap) < 0.03:
        return None
    thr = max(0.03, min(0.10, np.floor(abs(gap) * 50) / 50))
    sub = [g for g in ctx["bt"] if abs(g[0] - g[1]) >= thr]
    if len(sub) < 60:
        return None
    pe, me, act = _side_rows(sub, [g[0] > g[1] for g in sub])
    side = ctx["h"] if gap > 0 else ctx["a"]
    closer = "model" if abs(pe - act) < abs(me - act) else "market"
    return _card("split", side, f"When the model and market split by {thr * 100:.0f}+ points, the {closer} has been closer.",
                 f"The model's side won {act:.0%}; the model expected {pe:.0%}, the market {me:.0%} · {len(sub)} games.",
                 f"Here the model is {abs(gap) * 100:.0f} points higher on {ctx['lab'][side]} than the market. Backtest, {_seasons(ctx)}.",
                 {"type": "ratebars", "rows": [{"label": "MODEL EXPECTED", "v": round(pe, 3)}, {"label": "MARKET EXPECTED", "v": round(me, 3)},
                                               {"label": "ACTUALLY WON", "v": round(act, 3), "hl": True}], "axis": "WIN RATE OF THE MODEL'S SIDE"},
                 "Walk-forward backtest · market = closing line")


def v_dog(ctx):
    mp = ctx["mp"]
    ph, pm = mp["p_home"], mp["market"]["p_home"]
    if (ph > 0.5) == (pm > 0.5):
        return None
    sub = [g for g in ctx["bt"] if (g[0] > 0.5) != (g[1] > 0.5)]
    if len(sub) < 40:
        return None
    r = np.mean([_right(g[0], g[2]) for g in sub])
    side = ctx["h"] if ph > 0.5 else ctx["a"]
    q = ph if side == ctx["h"] else 1 - ph
    mq = pm if side == ctx["h"] else 1 - pm
    return _card("dog", side, f"When the model picks the market's underdog, it has been right {r:.0%} of the time.",
                 f"Here it picks {ctx['lab'][side]} at {q:.0%}; the market has them at {mq:.0%} · {len(sub)} past games.",
                 f"Games where the model and the market picked different winners. Backtest, {_seasons(ctx)}.",
                 {"type": "ratebars", "rows": [{"label": "MODEL RIGHT", "v": round(r, 3), "hl": True}, {"label": "MARKET RIGHT", "v": round(1 - r, 3)}],
                  "axis": "SHARE OF SPLIT PICKS EACH SIDE GOT RIGHT"},
                 "Exactly one side is right in these games")


def _bias(ctx, t):
    sig = ctx["mp"]["sigma"]
    res = []
    for r in ctx["walk"]:
        if t in (r["home"], r["away"]):
            pred = sig * norm.ppf(min(max(r["p"], 1e-4), 1 - 1e-4))
            d = r["margin"] - pred
            res.append(d if t == r["home"] else -d)
    if not res:
        return 0.0, 0
    return float(np.mean(res)) * len(res) / (len(res) + BIAS_K), len(res)


def v_bias(ctx):
    b = {t: _bias(ctx, t) for t in (ctx["a"], ctx["h"])}
    own = max(b, key=lambda t: abs(b[t][0]))
    if abs(b[own][0]) < BIAS_MIN:
        return None
    oth = ctx["a"] if own == ctx["h"] else ctx["h"]
    word = lambda x: "underrated" if x > 0 else "overrated"
    t2 = (f"It has been about right on {ctx['lab'][oth]} ({b[oth][0]:+.1f} per game)." if abs(b[oth][0]) < 1
          else f"It has {word(b[oth][0])} {ctx['lab'][oth]} by {abs(b[oth][0]):.1f} per game.")
    return _card("bias", own, f"The model has {word(b[own][0])} {ctx['lab'][own]} by {abs(b[own][0]):.1f} points a game this season.",
                 t2, f"Actual margin minus the model's predicted margin, {b[own][1]} games, shrunk toward zero for small samples. Dots: who picked each game right.",
                 _dots(ctx), "Walk-forward predictions: each week uses only games before it")


def v_teamrec(ctx):
    games = [r for r in ctx["walk"] if {r["home"], r["away"]} & {ctx["h"], ctx["a"]}]
    if len(games) < 6:
        return None
    y = [float(r["margin"] > 0) for r in games]
    mw = sum(_right(r["p"], v) for r, v in zip(games, y))
    kw = sum(_right(r["pm"], v) for r, v in zip(games, y))
    n = len(games)
    lead = "model" if mw > kw else "market" if kw > mw else None
    return _card("teamrec", ctx["fav"], f"Picking {ctx['lab'][ctx['a']]} and {ctx['lab'][ctx['h']]} games this season: model {mw}-{n - mw}, market {kw}-{n - kw}.",
                 f"{n} games · at this size a gap of a game or two is mostly luck." if lead else f"Dead even across {n} games.",
                 "Every game either team has played this season, picked walk-forward (each week from earlier games only).",
                 _dots(ctx), "Small sample: read the dots, not the record")


def v_recent(ctx):
    if not ctx["walk"]:
        return None
    last = max(r["week"] for r in ctx["walk"])
    games = [r for r in ctx["walk"] if r["week"] > last - 3]
    if len(games) < 20:
        return None
    y = [float(r["margin"] > 0) for r in games]
    mw = sum(_right(r["p"], v) for r, v in zip(games, y))
    kw = sum(_right(r["pm"], v) for r, v in zip(games, y))
    mb = np.mean([(r["p"] - v) ** 2 for r, v in zip(games, y)])
    kb = np.mean([(r["pm"] - v) ** 2 for r, v in zip(games, y)])
    n = len(games)
    return _card("recent", ctx["fav"], f"Last 3 weeks: the model picked {mw} of {n} winners, the market {kw}.",
                 f"Brier score {mb:.3f} vs. {kb:.3f} ({'model' if mb < kb else 'market'} better; lower wins).",
                 f"Every game in weeks {last - 2}-{last}, model picks made walk-forward.",
                 {"type": "ratebars", "rows": [{"label": "MODEL", "v": round(mw / n, 3), "hl": True}, {"label": "MARKET", "v": round(kw / n, 3)}],
                  "axis": "WINNERS PICKED, LAST 3 WEEKS"},
                 "Brier score: lower is better · market = closing line")


VARIANTS = {"conf": v_conf, "split": v_split, "dog": v_dog, "bias": v_bias, "teamrec": v_teamrec, "recent": v_recent}
