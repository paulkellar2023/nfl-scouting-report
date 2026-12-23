"""Weekly scout for new card ideas. Collects candidates (new nflverse data releases, nflreadr/nflreadpy release notes,
active NFL data repos on GitHub, analytics feeds), asks the LLM which could become a matchup card, and opens one GitHub
issue per idea (label `idea`). PK accepts or declines by adding the label `accepted` or `declined`.
Run: python -m pipeline.ideas  (needs GITHUB_TOKEN with issues:write, GITHUB_REPOSITORY, ANTHROPIC_API_KEY)."""
import datetime as dt
import json
import logging
import os
import re
import xml.etree.ElementTree as ET

import requests

from .config import LLM_MODEL

log = logging.getLogger("pipeline.ideas")
GH = "https://api.github.com"
MAX_IDEAS = 5
LABELS = {"idea": "1D76DB", "accepted": "0E8A16", "declined": "B60205"}
FEEDS = ["https://www.opensourcefootball.com/index.xml"]
REPORT = "site/data/ideas.json"  # the site's Idea scout page reads this; the last KEEP runs are kept
KEEP = 8
RELEASE_REPOS = ["nflverse/nflverse-data", "nflverse/nflreadr", "nflverse/nflreadpy", "nflverse/nfl4th"]
HAVE = ("team EPA per play (pass, rush), success rate, explosive plays, pressure, blitz, coverage shell, play action, "
        "motion, YAC over expected, broken tackles, red zone, third downs, down and distance, target zones, pass/run "
        "lean (PROE), run gaps, drives, field position, scoring by quarter, win-probability timeline, penalties, "
        "special teams EPA, field goals over expected, 4th-down decisions (nfl4th), Next Gen Stats (time to throw, "
        "aggressiveness, separation, rush yards over expected, 8+ box), PFR advanced (pressures, missed tackles), "
        "fantasy (expected points, WOPR, target share, snap trends, QBR), injuries, Elo, weather")
SHORTLIST = 10  # the LLM proposes up to this many; coverage checks then keep the best MAX_IDEAS
MOCK_BRANCH = "idea-mockups"  # mockup images live on their own branch, so main and the site never change
PROMPT = ("You scout data for an NFL weekly matchup site. Each game page shows cards: one headline that compares the two "
          "teams (or their players) plus one chart that shows the whole league with the two teams highlighted. "
          f"The site already has: {HAVE}.\n"
          "From the candidates in the JSON, pick at most {n} that could become a NEW card. Only pick a candidate if its data "
          "is free, can be downloaded by a script (no scraping behind logins, no paid API), updates at least weekly during "
          "the season, and is at team or player level. Skip anything the site already has. It is fine to pick none.\n"
          "Each idea must also use a chart the site does not publish. Choose the mockup chart type from this list only: "
          "{types}.\n"
          "Return only a JSON object: {{\"ideas\": [...], \"skipped\": [...]}}. \"skipped\" lists every other candidate as "
          "{{\"url\": candidate url, \"reason\": a few words on why it is not a card}}. Each item in \"ideas\": {{\"url\": candidate url, \"name\": short name, \"why\": one sentence on "
          "what is new, \"card\": an example card headline, \"access\": how a Python script would load it, "
          "\"data_url\": a direct link to the data file or API if the candidate text shows one, else null, "
          "\"coverage\": what you can tell about seasons, teams and update frequency, \"effort\": \"S\", \"M\" or \"L\", "
          "\"score\": 1-10 for how much it would add, \"mockup\": {{\"type\": one type from the list, \"title\": the card "
          "headline, \"metric\": axis label with units, \"lo\": a realistic low value, \"hi\": a realistic high value, "
          "\"categories\": up to 8 short labels (sub-measures, or two time points for slope and dumbbell)}}}}.")


def _gh(method, path, token, **kw):
    r = requests.request(method, GH + path, timeout=30, headers={"Authorization": f"Bearer {token}",
                         "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}, **kw)
    r.raise_for_status()
    return r.json() if r.text else {}


def candidates(token, since, src=None):
    """src: a list that gets one {name, ok, n, error} per source, for the report."""
    out, src = [], src if src is not None else []

    def note(name, n0, err=None):
        src.append({"name": name, "ok": err is None, "n": len(out) - n0, "error": err})
    for repo in RELEASE_REPOS:
        n0 = len(out)
        try:
            for rel in _gh("GET", f"/repos/{repo}/releases?per_page=30", token):
                if (rel.get("published_at") or rel.get("created_at") or "") >= since.isoformat():
                    out.append({"source": f"{repo} release", "title": rel.get("name") or rel.get("tag_name"),
                                "url": rel["html_url"], "text": (rel.get("body") or "")[:1500]})
            note(f"{repo} releases", n0)
        except Exception as e:
            log.warning("ideas: %s releases failed: %s", repo, e)
            note(f"{repo} releases", n0, str(e)[:160])
    n0 = len(out)
    try:
        q = f"nfl (data OR stats OR analytics) in:name,description,topics pushed:>{since.date()} stars:>=10"
        for it in _gh("GET", "/search/repositories", token, params={"q": q, "sort": "stars", "per_page": 20})["items"]:
            out.append({"source": "GitHub repo", "title": it["full_name"], "url": it["html_url"],
                        "text": (it.get("description") or "")[:400]})
        note("GitHub repo search", n0)
    except Exception as e:
        log.warning("ideas: repo search failed: %s", e)
        note("GitHub repo search", n0, str(e)[:160])
    for url in FEEDS:
        n0 = len(out)
        try:
            r = requests.get(url, timeout=30, headers={"User-Agent": "the-drill-down-ideas/1.0"})
            r.raise_for_status()
            root = ET.fromstring(r.content)
            for it in root.iter():
                tag = it.tag.split("}")[-1]
                if tag not in ("item", "entry"):
                    continue
                f = {c.tag.split("}")[-1]: c for c in it}
                link = f.get("link")
                href = (link.get("href") or link.text) if link is not None else None
                body = next((f[k] for k in ("description", "content", "summary") if k in f), None)  # Elements are falsy: no `or`
                text = re.sub(r"<[^>]+>", " ", (body.text if body is not None else "") or "")
                if href:
                    out.append({"source": url.split("/")[2], "title": (f["title"].text if "title" in f else "") or "",
                                "url": href, "text": " ".join(text.split())[:600]})
            note(url.split("/")[2], n0)
        except Exception as e:
            log.warning("ideas: feed %s failed: %s", url, e)
            note(url.split("/")[2], n0, str(e)[:160])
    return out


def triage(cands, n=SHORTLIST):
    import anthropic

    from .mockups import NEW_TYPES

    types = "; ".join(f"{k} ({v})" for k, v in NEW_TYPES.items())
    msg = anthropic.Anthropic().messages.create(model=LLM_MODEL, max_tokens=12000, system=PROMPT.format(n=n, types=types),
                                                messages=[{"role": "user", "content": json.dumps(cands)}])
    text = "".join(b.text for b in msg.content if b.type == "text")
    triage.error = None
    try:
        m = re.search(r"\{.*\}", text, re.S)
        j = json.loads(m.group(0)) if m else {}
    except ValueError:  # an old-style bare array, or broken JSON
        try:
            a = re.search(r"\[.*\]", text, re.S)
            j = {"ideas": json.loads(a.group(0))} if a else {}
        except ValueError as e:
            j, triage.error = {}, f"the LLM reply was not valid JSON ({e})"[:200]
    if not isinstance(j, dict):
        j = {}
    if not j:
        triage.error = triage.error or f"no JSON in the LLM reply ({len(text)} characters, stop: {msg.stop_reason})"
        log.warning("ideas: %s", triage.error)
    ideas, skipped = j.get("ideas") or [], j.get("skipped") or []
    urls = {c["url"] for c in cands}
    triage.skipped = [x for x in skipped if isinstance(x, dict) and x.get("url") in urls]
    return [i for i in ideas if isinstance(i, dict) and i.get("url") in urls][:n]  # only real candidate links


def _recent(ts, days):
    try:
        return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")) >= dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    except ValueError:
        return False


def coverage(idea, token):
    """Checks the data, not the LLM's word. Returns (status, note). status: weekly, stale, unverified."""
    season = str(dt.date.today().year if dt.date.today().month >= 8 else dt.date.today().year - 1)
    m = re.match(r"https://github.com/([^/]+/[^/]+)(?:/releases/tag/([^/?#]+))?", idea["url"])
    try:
        if m and m.group(2):  # a data release: does it have this season's file, updated in the last 10 days?
            rel = _gh("GET", f"/repos/{m.group(1)}/releases/tags/{m.group(2)}", token)
            cur = [a for a in rel.get("assets", []) if season in a["name"]]
            fresh = [a for a in cur if _recent(a.get("updated_at"), 10)]
            if fresh:
                return "weekly", f"{len(cur)} file(s) for {season}; newest updated {max(a['updated_at'] for a in fresh)[:10]}"
            if cur:
                return "stale", f"{season} file(s) exist but none updated in the last 10 days"
            if not rel.get("assets"):  # the lookup found no files at all: cannot tell, so do not drop the idea
                return "unverified", "the release lists no files, so the data could not be checked"
            return "stale", f"no {season} file in this release ({len(rel['assets'])} files in all)"
        if m:  # a repo: recent commits and data files that name this season?
            info = _gh("GET", f"/repos/{m.group(1)}", token)
            tree = _gh("GET", f"/repos/{m.group(1)}/git/trees/{info['default_branch']}?recursive=1", token).get("tree", [])
            data = [t["path"] for t in tree if re.search(r"\.(csv|parquet|json|rds)(\.gz)?$", t["path"]) and season in t["path"]]
            if data and _recent(info.get("pushed_at"), 14):
                return "weekly", f"{len(data)} {season} data file(s); last push {info['pushed_at'][:10]}"
            if not _recent(info.get("pushed_at"), 14):
                return "stale", f"no push since {str(info.get('pushed_at'))[:10]}"
            return "unverified", f"active repo (last push {info['pushed_at'][:10]}) but no {season} data files found"
        if idea.get("data_url"):
            r = requests.head(idea["data_url"], timeout=20, allow_redirects=True)
            lm = r.headers.get("Last-Modified")
            if r.ok and lm:
                when = dt.datetime.strptime(lm, "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=dt.timezone.utc)
                return ("weekly" if _recent(when.isoformat(), 10) else "stale"), f"data link answers; last modified {when.date()}"
            return ("unverified" if r.ok else "stale"), f"data link answers {r.status_code}, no last-modified date"
    except Exception as e:
        return "unverified", f"check failed: {type(e).__name__}"
    return "unverified", "article or post: no data file to check"


def upload(repo, token, path, local):
    """Put a mockup PNG on the idea-mockups branch (made from main on first use). Returns its raw URL."""
    import base64

    try:
        _gh("GET", f"/repos/{repo}/branches/{MOCK_BRANCH}", token)
    except requests.HTTPError:
        sha = _gh("GET", f"/repos/{repo}/git/ref/heads/main", token)["object"]["sha"]
        _gh("POST", f"/repos/{repo}/git/refs", token, json={"ref": f"refs/heads/{MOCK_BRANCH}", "sha": sha})
    with open(local, "rb") as f:
        _gh("PUT", f"/repos/{repo}/contents/{path}", token, json={
            "message": f"Idea mockup {path}", "branch": MOCK_BRANCH, "content": base64.b64encode(f.read()).decode()})
    return f"https://raw.githubusercontent.com/{repo}/{MOCK_BRANCH}/{path}"


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    token, repo = os.environ["GITHUB_TOKEN"], os.environ["GITHUB_REPOSITORY"]
    if os.environ.get("IDEAS_REFRESH_ONLY") == "1":  # update decisions and mockups on the scout page, no scouting
        save_report(None, [x for st in ("open", "closed")
                           for x in _gh("GET", f"/repos/{repo}/issues?labels=idea&state={st}&per_page=100", token)],
                    merged=merged_ideas(repo, token))
        return
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(os.environ.get("IDEAS_DAYS", "8")))
    for name, color in LABELS.items():
        try:
            _gh("POST", f"/repos/{repo}/labels", token, json={"name": name, "color": color})
        except requests.HTTPError:
            pass  # already exists
    seen, issues = set(), []
    for state in ("open", "closed"):
        for iss in _gh("GET", f"/repos/{repo}/issues?labels=idea&state={state}&per_page=100", token):
            seen |= set(re.findall(r"https?://\S+", iss.get("body") or ""))
            issues.append(iss)
    src = []
    found = candidates(token, since, src)
    cands = list({c["url"]: c for c in found if c["url"] not in seen}.values())
    log.info("ideas: %d new candidates", len(cands))
    run = {"date": dt.date.today().isoformat(), "days": int(os.environ.get("IDEAS_DAYS", "8")),
           "url": f"https://github.com/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}" if os.environ.get("GITHUB_RUN_ID") else None,
           "sources": src, "found": len(found), "new": len(cands), "shortlist": 0, "ideas": [], "skipped": []}
    if not cands:
        save_report(run, issues, merged=merged_ideas(repo, token))
        return
    from .mockups import NEW_TYPES, render

    ideas, short = [], triage(cands[:80])
    title = {c["url"]: c["title"] for c in cands}
    run["shortlist"], run["error"] = len(short), triage.error
    run["skipped"] = [{"title": title.get(x["url"], x["url"]), "url": x["url"], "reason": str(x.get("reason", ""))[:160]}
                      for x in getattr(triage, "skipped", [])]
    log.info("ideas: the LLM shortlisted %d of %d and gave reasons for skipping %d", len(short), min(len(cands), 80), len(run["skipped"]))
    for i in short:
        i["cov"], i["cov_note"] = coverage(i, token)
        rec = {k: i.get(k) for k in ("name", "url", "why", "card", "effort", "score")}
        rec.update(chart=(i.get("mockup") or {}).get("type"), check=i["cov"], check_note=i["cov_note"])
        run["ideas"].append(rec)
        i["_rec"] = rec
        if i["cov"] == "stale" or (i.get("mockup") or {}).get("type") not in NEW_TYPES:
            rec.update(result="dropped", reason=i["cov_note"] if i["cov"] == "stale" else f"chart type {rec['chart']} is not a new type")
            log.info("ideas: dropped %s (%s; mockup %s)", i.get("name"), i["cov_note"], (i.get("mockup") or {}).get("type"))
            continue
        i["rank"] = float(i.get("score", 0) or 0) + (3 if i["cov"] == "weekly" else 0)  # verified weekly data ranks first
        ideas.append(i)
    ideas = sorted(ideas, key=lambda i: -i["rank"])
    for i in ideas[MAX_IDEAS:]:
        i["_rec"].update(result="dropped", reason=f"ranked below the top {MAX_IDEAS} this week")
    ideas = ideas[:MAX_IDEAS]
    stamp = f"{dt.date.today().isoformat()}/{os.environ.get('GITHUB_RUN_ID', 'local')}"  # unique per run
    for k, i in enumerate(ideas):
        img = ""
        try:
            local = f"/tmp/idea_{k}.png"
            if render(i["mockup"], local, i["url"]):
                i["_rec"]["img"] = upload(repo, token, f'{stamp}/idea_{k}.png', local)
                img = f"![mockup]({i['_rec']['img']})\n\n"
        except Exception as e:
            log.warning("ideas: mockup for %s failed: %s", i.get("name"), e)
        badge = {"weekly": "✅ Verified: updates weekly", "unverified": "⚠️ Not verified"}[i["cov"]]
        body = (f"{img}**Source:** {i['url']}\n\n**What is new:** {i.get('why', '')}\n\n**Example card:** {i.get('card', '')}\n\n"
                f"**New chart type:** {i['mockup']['type']} (mockup above, made-up data)\n\n"
                f"**Data coverage:** {badge}. {i['cov_note']}. LLM read: {i.get('coverage', '')}\n\n"
                f"**How to load it:** {i.get('access', '')}\n\n"
                f"**Effort:** {i.get('effort', '?')} · **Score:** {i.get('score', '?')}/10\n\n---\n"
                "Decide: add the label `accepted` or `declined`. Accepted ideas are the queue for new cards. "
                "Found by the weekly idea scout (LLM triage; check the source before building).")
        iss = _gh("POST", f"/repos/{repo}/issues", token, json={"title": f"Card idea: {i.get('name', 'untitled')}"[:120],
                                                                "body": body, "labels": ["idea"]})
        i["_rec"].update(result="opened", issue=iss.get("number"), issue_url=iss.get("html_url"))
        issues.append(iss)
        log.info("ideas: opened %s", i.get("name"))
    log.info("ideas: %d issues opened", len(ideas))
    save_report(run, issues, merged=merged_ideas(repo, token))


def merged_ideas(repo, token):
    """Issue numbers whose idea/N pull request was merged (by hand or by build-idea)."""
    try:
        prs = _gh("GET", f"/repos/{repo}/pulls?state=closed&per_page=100", token)
    except Exception as e:
        log.warning("ideas: pull request list failed: %s", e)
        return set()
    return {int(p["head"]["ref"].split("/")[1]) for p in prs
            if p.get("merged_at") and re.fullmatch(r"idea/\d+", p.get("head", {}).get("ref", ""))}


def save_report(run, issues, path=REPORT, merged=()):
    """Add this run to the site's scout report (newest first, last KEEP runs) with every idea issue's decision."""
    try:
        old = json.loads(open(path).read()) if os.path.exists(path) else {}
    except ValueError:
        old = {}
    def status(iss):
        labs = {lb["name"] for lb in iss.get("labels", [])}
        return ("built" if "built" in labs or iss.get("number") in merged else "review" if "needs-review" in labs else "accepted" if "accepted" in labs else
                "declined" if "declined" in labs else "closed" if iss.get("state") == "closed" else "waiting")
    def field(body, label):  # one "**Label:** text" line from the issue body the scout wrote
        m = re.search(rf"\*\*{label}:\*\* *(.+)", body or "")
        return m.group(1).strip()[:300] if m else None

    def entry(x):
        body = x.get("body") or ""
        img = re.search(r"!\[mockup\]\((https://raw\.githubusercontent\.com/[^)\s]+)\)", body)  # mockups live on the repo's own branch
        chart = field(body, "New chart type")
        return {"number": x["number"], "title": (x.get("title") or "").removeprefix("Card idea: "), "url": x.get("html_url"),
                "opened": (x.get("created_at") or "")[:10], "status": status(x), "img": img.group(1) if img else None,
                "why": field(body, "What is new"), "card": field(body, "Example card"),
                "chart": chart.split(" ")[0] if chart else None, "source": field(body, "Source")}
    out = {"updated": (run or {}).get("date") or dt.date.today().isoformat(),
           "runs": ([run] if run else []) + (old.get("runs") or [])[:KEEP - bool(run)],
           "issues": sorted((entry(x) for x in issues if x.get("number")), key=lambda x: -x["number"])}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    log.info("ideas: report saved to %s", path)


if __name__ == "__main__":
    main()
