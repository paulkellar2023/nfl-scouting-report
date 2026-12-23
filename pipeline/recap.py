"""The Recap: an article on the model's season so far and last week, from the published picks in record.json.
The LLM writes it from a facts payload; every number in the text must appear in the facts, else a template is used.
The article is cached by a hash of the facts, so the LLM runs only when a new week is graded."""
import datetime as dt
import hashlib
import json
import logging
import os
import re
from pathlib import Path

from .config import LLM_MODEL
from .summary import _nums

log = logging.getLogger(__name__)
VERSION = "3"  # bump to rewrite cached recaps after a prompt or template change
MIN_GAMES = 8
SECTIONS = ("big_picture", "last_week", "worked", "missed", "market", "watch")
SYSTEM = (
    "You write the weekly season recap for The Drill Down, an NFL analytics site whose model gives a win probability "
    "for every game and is graded against the betting market. Write for fans who know the numbers, in a plain, "
    "honest voice: say clearly when the model is doing badly, and do not oversell small samples.\n"
    "`verdict` says who leads on winners picked and on Brier score: every claim about who is ahead or behind, the "
    "headline included, must match it.\n"
    "Return only a JSON object with these keys:\n"
    '"headline": one line, at most 12 words, the main story of the season so far.\n'
    '"dek": one sentence under the headline.\n'
    '"teaser": two sentences for the home page.\n'
    '"sections": an object with keys big_picture, last_week, worked, missed, market, watch. Each value is '
    '{"heading": short heading, "paragraphs": [1 or 2 paragraphs]}.\n'
    "big_picture: the season record and trend, from `season` and `weekly`. last_week: `last_week`, with its best call "
    "and worst miss. worked: the calls in `hits`. missed: the calls in `misses`. market: model vs market, from "
    "`season` (disagreements, Brier scores) and `trend`. watch: this week's biggest splits from the market in "
    "`this_week`; if it is empty, what the next weeks will show.\n"
    "Rules: use only facts and numbers from the JSON, written exactly as given. This holds for numbers written as words "
    "too: never count weeks, games or teams yourself. Say nothing about weeks after `this_week`, and draw no conclusion "
    "the numbers do not show directly. Percentages as whole numbers with a percent sign. Team names as given. Never mention the JSON, missing data or 'the data'. No betting advice, no "
    "hype words, no em dashes. Each paragraph 2 to 4 sentences. 350 to 650 words in all."
)
LAST_ERR = None


def _pct(a, b):
    return round(100 * a / b) if b else 0


def _row(g, M):
    """One graded game, from the model's side."""
    pick = g["home"] if g["p"] >= 0.5 else g["away"]
    p = g["p"] if pick == g["home"] else 1 - g["p"]
    mk = None if g.get("pm") is None else (g["pm"] if pick == g["home"] else 1 - g["pm"])
    win = g["home"] if g["y"] == 1 else g["away"]
    lose = g["away"] if win == g["home"] else g["home"]
    return {"week": g["week"], "game": f"{M[g['away']]['name']} at {M[g['home']]['name']}", "pick": M[pick]["name"],
            "model_pct": round(100 * p), "market_pct": None if mk is None else round(100 * mk),
            "final": f"{M[win]['name']} {g['final'][win]}, {M[lose]['name']} {g['final'][lose]}",
            "right": pick == win, "market_right": None if mk is None else (mk >= 0.5) == (pick == win),
            "split": mk is not None and (mk >= 0.5) != (p >= 0.5), "gap": 0 if mk is None else abs(p - mk)}


def _tally(rows):
    m = [r for r in rows if r["market_pct"] is not None]
    d = [r for r in rows if r["split"]]
    return {"games": len(rows), "model_right": sum(r["right"] for r in rows), "model_right_pct": _pct(sum(r["right"] for r in rows), len(rows)),
            "market_games": len(m), "market_right": sum(r["market_right"] for r in m), "market_right_pct": _pct(sum(r["market_right"] for r in m), len(m)),
            "disagreed": len(d), "model_right_when_disagreed": sum(r["right"] for r in d)}


def _r3(x):
    return None if x is None else round(x, 3)


def _call(r):
    return {k: r[k] for k in ("week", "game", "pick", "model_pct", "market_pct", "final")}


def facts(record, M, this_week=None, today=None):
    """Facts payload for the article, or None before MIN_GAMES published picks are graded."""
    pub = (record or {}).get("published") or {}
    rows = [_row(g, M) for g in pub.get("games", []) if g.get("y") is not None and g.get("p") is not None]
    if len(rows) < MIN_GAMES:
        return None
    weeks = sorted({r["week"] for r in rows})
    last = [r for r in rows if r["week"] == weeks[-1]]
    won, lost = [r for r in last if r["right"]], [r for r in last if not r["right"]]
    weekly = [{"week": w, **{k: v for k, v in _tally([r for r in rows if r["week"] == w]).items() if k in ("games", "model_right", "market_right")}} for w in weeks]
    conf = [r for r in rows if r["model_pct"] >= 70]
    hits = sorted([r for r in rows if r["right"] and r["split"]], key=lambda r: -r["gap"])[:3]
    misses = sorted([r for r in rows if not r["right"]], key=lambda r: -r["model_pct"])[:3]
    cum = pub.get("cum") or []
    t = _tally(rows)
    mb, kb = _r3((pub.get("model") or {}).get("brier")), _r3((pub.get("market") or {}).get("brier"))
    lead = lambda a, b, lower=False: "tied" if a == b else ("model" if (a < b if lower else a > b) else "market")
    f = {"verdict": {"more_winners_picked": lead(t["model_right"], t["market_right"]),
                     "better_brier_score": None if mb is None or kb is None else lead(mb, kb, lower=True),
                     "note": "Use these words for who leads. A side that trails has a deficit, not a lead."},
         "season": {"year": record["season"], "first_week": weeks[0], "last_week": weeks[-1], **t,
                    "model_brier": mb, "market_brier": kb,
                    "confident_picks_70_pct_plus": len(conf), "confident_right": sum(r["right"] for r in conf)},
         "weekly": weekly,
         "last_week": {"week": weeks[-1], **_tally(last),
                       "best_call": _call(max(won, key=lambda r: (r["split"], r["gap"], r["model_pct"]))) if won else None,
                       "worst_miss": _call(max(lost, key=lambda r: r["model_pct"])) if lost else None},
         "hits": [_call(r) for r in hits], "misses": [_call(r) for r in misses],
         "trend": {k: {"week": c["week"], "model_brier": _r3(c["model"]), "market_brier": _r3(c["market"])}
                   for k, c in (("first", cum[0]), ("latest", cum[-1]))} if len(cum) > 1 else None,
         "this_week": this_week or [],
         "as_of": (today or dt.date.today()).isoformat()}
    return f


def splits(games_json, M, k=2):
    """This week's biggest model vs market splits, from the week board (games.json)."""
    out = []
    for g in (games_json or {}).get("games", []):
        m = g.get("model") or {}
        if g.get("final") or m.get("p_home") is None or m.get("mkt") is None:
            continue
        side = g["home"] if m["p_home"] > m["mkt"] else g["away"]
        p = m["p_home"] if side == g["home"] else 1 - m["p_home"]
        q = m["mkt"] if side == g["home"] else 1 - m["mkt"]
        out.append({"game": f"{M[g['away']]['name']} at {M[g['home']]['name']}", "model_likes": M[side]["name"],
                    "model_pct": round(100 * p), "market_pct": round(100 * q), "gap_points": round(100 * (p - q))})
    return sorted(out, key=lambda x: -x["gap_points"])[:k]


def charts(record, games_json=None):
    """Chart data for each section, rebuilt every run from the graded picks (abbreviations, probabilities 0-100)."""
    gs = sorted([g for g in ((record or {}).get("published") or {}).get("games", []) if g.get("y") is not None and g.get("p") is not None],
                key=lambda g: (g["week"], g["id"]))
    if not gs:
        return {}
    win = lambda g: g["home"] if g["y"] == 1 else g["away"]
    for_ = lambda g, q, t: round(100 * (q if t == g["home"] else 1 - q))
    mok = lambda g: (g["p"] >= 0.5) == (g["y"] == 1)
    kok = lambda g: None if g.get("pm") is None else (g["pm"] >= 0.5) == (g["y"] == 1)
    lab = lambda g: f"{g['away']} at {g['home']}"
    score = lambda g: f"{win(g)} {g['final'][win(g)]}-{g['final'][g['home'] if win(g) == g['away'] else g['away']]}"

    def cat(g):
        a, b = mok(g), kok(g)
        return "both" if a and b else "model" if a else "market" if b else "none"
    weeks = sorted({g["week"] for g in gs})
    last = [g for g in gs if g["week"] == weeks[-1] and g.get("pm") is not None]
    pick = lambda g: g["home"] if g["p"] >= 0.5 else g["away"]

    def call(g):
        t = pick(g)
        return {"label": lab(g), "team": t, "week": g["week"], "model": for_(g, g["p"], t),
                "market": None if g.get("pm") is None else for_(g, g["pm"], t), "right": mok(g), "final": score(g)}
    split = [g for g in gs if g.get("pm") is not None and (g["p"] >= 0.5) != (g["pm"] >= 0.5)]
    run, edge = [], 0
    for g in gs:
        if g.get("pm") is None:
            continue
        edge += int(mok(g)) - int(kok(g))
        run.append({"week": g["week"], "edge": edge})
    def cell(g):
        mp = pick(g)
        tip = [f"{lab(g)}", f"Final: {score(g)}", f"Model: {mp} {for_(g, g['p'], mp)}% " + ("\u2713" if mok(g) else "\u2717")]
        if g.get("pm") is not None:
            kp = g["home"] if g["pm"] >= 0.5 else g["away"]
            tip.append(f"Market: {kp} {for_(g, g['pm'], kp)}% " + ("\u2713" if kok(g) else "\u2717"))
        return {"c": cat(g), "id": g["id"], "t": tip}
    out = {"big_picture": {"type": "waffle", "season": record.get("season"),
                           "weeks": [{"week": w, "games": [cell(g) for g in gs if g["week"] == w]} for w in weeks]},
           "last_week": {"type": "dumbbell", "week": weeks[-1], "rows": sorted(
               [{"label": lab(g), "team": win(g), "model": for_(g, g["p"], win(g)), "market": for_(g, g["pm"], win(g)), "final": score(g)} for g in last],
               key=lambda r: r["model"] - r["market"], reverse=True)},
           "worked": {"type": "calls", "rows": [call(g) for g in sorted([g for g in split if mok(g)], key=lambda g: -abs(g["p"] - g["pm"]))[:5]]},
           "missed": {"type": "calls", "rows": [call(g) for g in sorted([g for g in gs if not mok(g)], key=lambda g: -abs(g["p"] - 0.5))[:5]]},
           "market": {"type": "race", "weeks": weeks, "pts": run}}
    rows = []
    for g in (games_json or {}).get("games", []):
        m = g.get("model") or {}
        if g.get("final") or m.get("p_home") is None or m.get("mkt") is None:
            continue
        t = g["home"] if m["p_home"] > m["mkt"] else g["away"]
        rows.append({"label": f"{g['away']} at {g['home']}", "team": t, "model": for_(g, m["p_home"], t), "market": for_(g, m["mkt"], t)})
    if rows:
        out["watch"] = {"type": "arrows", "week": games_json.get("week"), "rows": sorted(rows, key=lambda r: r["market"] - r["model"])[:6]}
    return out


def fallback(f):
    """Template article from the same facts."""
    s, lw = f["season"], f["last_week"]
    who = "ahead of" if s["model_right"] > s["market_right"] else "behind" if s["model_right"] < s["market_right"] else "level with"
    sec = {"big_picture": ("The season so far", [
        f"Since week {s['first_week']}, the model has picked {s['model_right']} of {s['games']} winners ({s['model_right_pct']}%). "
        f"The market picked {s['market_right']} of {s['market_games']} ({s['market_right_pct']}%), so the model is {who} the market."]),
        "last_week": (f"Week {lw['week']}", [
            f"The model went {lw['model_right']} of {lw['games']} and the market {lw['market_right']} of {lw['market_games']}."
            + (f" Best call: {lw['best_call']['pick']} at {lw['best_call']['model_pct']}% ({lw['best_call']['final']})." if lw["best_call"] else "")
            + (f" Worst miss: {lw['worst_miss']['pick']} at {lw['worst_miss']['model_pct']}% ({lw['worst_miss']['final']})." if lw["worst_miss"] else "")])}
    if f["hits"]:
        sec["worked"] = ("Where it worked", [" ".join(
            f"Week {h['week']}: {h['pick']} at {h['model_pct']}% while the market had {h['market_pct']}% ({h['final']})." for h in f["hits"])])
    if f["misses"]:
        sec["missed"] = ("Where it missed", [" ".join(
            f"Week {m['week']}: {m['pick']} at {m['model_pct']}% ({m['final']})." for m in f["misses"])])
    sec["market"] = ("Model vs. market", [
        f"The two disagreed on {s['disagreed']} games and the model was right in {s['model_right_when_disagreed']}."
        + (f" Brier score: model {s['model_brier']}, market {s['market_brier']} (lower is better)." if s["model_brier"] is not None else "")])
    if f["this_week"]:
        sec["watch"] = ("What to watch", [" ".join(
            f"{x['game']}: the model gives the {x['model_likes']} {x['model_pct']}%, the market {x['market_pct']}%." for x in f["this_week"])])
    head = f"The model is {who} the market after {s['games']} graded picks"
    return {"headline": head, "dek": f"{s['model_right']} of {s['games']} winners picked since week {s['first_week']}.",
            "teaser": sec["big_picture"][1][0],
            "sections": [{"key": k, "heading": h, "paragraphs": p} for k, (h, p) in sec.items()]}


def _text(a):
    return " ".join([a["headline"], a["dek"], a["teaser"]] + [x for s in a["sections"] for x in [s["heading"], *s["paragraphs"]]])


def _parse(raw):
    j = json.loads(re.sub(r"^```(?:json)?|```$", "", raw.strip()).strip())
    secs = j["sections"]
    out = {"headline": j["headline"].strip(), "dek": j["dek"].strip(), "teaser": j["teaser"].strip(),
           "sections": [{"key": k, "heading": secs[k]["heading"].strip(), "paragraphs": [p.strip() for p in secs[k]["paragraphs"] if p.strip()]}
                        for k in SECTIONS if k in secs]}
    if len(out["sections"]) < len(SECTIONS) - 1:
        raise ValueError(f"sections: {[s['key'] for s in out['sections']]}")
    return out


def write(f):
    """(article, "llm" | "rule")."""
    global LAST_ERR
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return fallback(f), "rule"
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=key)
        allowed = _nums(json.dumps(f)) | {str(i) for i in range(11)}
        for attempt in range(2):
            msg = client.messages.create(model=LLM_MODEL, max_tokens=12000, system=SYSTEM,
                                         messages=[{"role": "user", "content": json.dumps(f)}])
            raw = "".join(b.text for b in msg.content if b.type == "text").replace("\u2014", ",")
            try:
                a = _parse(raw)
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                LAST_ERR = f"bad JSON: {type(e).__name__}: {str(e)[:120]}"
                log.warning("recap: attempt %d %s", attempt + 1, LAST_ERR)
                continue
            bad = _nums(_text(a)) - allowed
            if not bad:
                return a, "llm"
            LAST_ERR = f"used numbers not in the facts {sorted(bad)[:5]}"
            log.warning("recap: attempt %d %s", attempt + 1, LAST_ERR)
    except Exception as e:  # never fail the build on the recap
        LAST_ERR = f"{type(e).__name__}: {str(e)[:200]}"
        log.warning("recap: API call failed (%s)", LAST_ERR)
    return fallback(f), "rule"


def build(site, season, week, M, synthetic):
    """Write data/<season>/recap.json. Returns its source ("llm", "rule", "cached") or None when too early."""
    base = Path(site) / "data" / str(season)
    rp = base / "record.json"
    if not rp.exists():
        return None
    gj = base / f"wk{week:02d}" / "games.json" if isinstance(week, int) else None
    rec, board = json.loads(rp.read_text()), (json.loads(gj.read_text()) if gj and gj.exists() else None)
    f = facts(rec, M, splits(board, M) if board else None)
    if f is None:
        return None
    h = hashlib.sha1((VERSION + json.dumps({k: v for k, v in f.items() if k != "as_of"}, sort_keys=True)).encode()).hexdigest()[:12]
    out = base / "recap.json"
    old = json.loads(out.read_text()) if out.exists() else {}
    ch = charts(rec, board)  # charts change every run (this week's lines move), the article only with the facts
    if old.get("hash") == h and old.get("src") == "llm":
        old["charts"] = ch
        out.write_text(json.dumps(old, separators=(",", ":")))
        return "cached"
    a, src = write(f)
    out.write_text(json.dumps({"season": season, "as_of": f["as_of"], "hash": h, "src": src, "season_stats": f["season"],
                               "last_week": {k: f["last_week"][k] for k in ("week", "games", "model_right", "market_right", "market_games")},
                               **a, "charts": ch}, separators=(",", ":")))
    return src
