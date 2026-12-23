"""Checks an auto-built card before it can merge without review. Run from the repo root after the builder edits files:
    python -m pipeline.idea_gate            (writes /tmp/gate.json and /tmp/gate.md, exits 0)
gate.json: {"ok": all checks passed, "auto": ok and nothing needs a human (no new data hosts), "reasons": [...], "types": [...]}.
The builder's code is untrusted: these checks are deliberately strict, and anything unusual goes to a person."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ALLOWED = re.compile(r"^(pipeline/[a-z0-9_]+\.py|site/app\.js|site/style\.css|site/methods\.html|README\.md)$")
LOCKED = {"pipeline/config.py", "pipeline/notify.py", "pipeline/snaps.py", "pipeline/ideas.py", "pipeline/idea_gate.py",
          "pipeline/health.py", "pipeline/load.py"}  # email, secrets, the scout, this gate; load.py: new sources go in their own module
RISKY = [r"\bsubprocess\b", r"\bos\.system\b", r"\bos\.popen\b", r"(?<![\w.])eval\(", r"(?<![\w.])exec\(", r"__import__",
         r"\bos\.environ\b", r"\bgetenv\b", r"\bsocket\b", r"\bbase64\b", r"\bpickle\b", r"\bshutil\.rmtree\b",
         r"\bfetch\(", r"XMLHttpRequest", r"<script", r"\bimport\(", r"document\.cookie", r"localStorage\.setItem"]
HOSTS = {"github.com", "raw.githubusercontent.com", "objects.githubusercontent.com", "api.github.com", "nflverse.com",
         "nflreadr.nflverse.com", "nflreadpy.nflverse.com", "github.io"}


def sh(*cmd, cwd=None, timeout=1800):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout + r.stderr


def changed():
    _, out = sh("git", "status", "--porcelain", "--untracked-files=all")
    return [line[3:].strip().strip('"') for line in out.splitlines() if line.strip()]


def added_lines():
    """Added lines of tracked files plus every line of new files."""
    _, diff = sh("git", "diff", "--unified=0", "HEAD")
    lines = [x[1:] for x in diff.splitlines() if x.startswith("+") and not x.startswith("+++")]
    _, new = sh("git", "ls-files", "--others", "--exclude-standard")
    for f in new.split():
        try:
            lines += Path(f).read_text(errors="replace").splitlines()
        except OSError:
            pass
    return lines


def host_ok(h):
    h = h.lower().split(":")[0]
    return h in HOSTS or h.endswith(".github.io") or h.endswith(".nflverse.com")


def card_ids(site):
    """Every card id in the game files of a built site."""
    out = set()

    def walk(o):
        if isinstance(o, dict):
            if isinstance(o.get("id"), str) and ":" in o["id"] and "kind" in o:
                out.add(o["id"].split(":")[0])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for f in Path(site, "data").glob("*/wk*/*_*_*_*.json"):
        try:
            walk(json.loads(f.read_text()))
        except ValueError:
            pass
    return out


def build(args, label, types, reasons, notes):
    """Build a copy of the repo (the build writes model/cache), then check health and that a new card appears."""
    with tempfile.TemporaryDirectory() as tmp:
        repo, site = Path(tmp) / "repo", Path(tmp) / "site"
        shutil.copytree(".", repo, ignore=shutil.ignore_patterns(".git", "site"))  # the build reads only --site, a fresh folder
        code, log = sh(sys.executable, "-m", "pipeline.build", *args, "--no-llm", "--site", str(site), cwd=repo)
        if code:
            reasons.append(f"{label} build failed: {log.strip().splitlines()[-1][:200] if log.strip() else 'no output'}")
            return
        try:
            h = json.loads((site / "data" / "health.json").read_text())
        except (OSError, ValueError):
            reasons.append(f"{label} build wrote no health file")
            return
        if h.get("errors"):
            reasons.append(f"{label} build has health errors: {h['errors'][:2]}")
        notes.extend(f"{label} warning: {w}" for w in h.get("warnings", [])[:5])
        seen = card_ids(site) & types
        if types and not seen:
            reasons.append(f"{label} build: the new card ({', '.join(sorted(types))}) appears on no game")
        else:
            notes.append(f"{label} build: new card on games ({', '.join(sorted(seen))})")


def main():
    reasons, review, notes = [], [], []
    files = changed()
    if not files:
        reasons.append("the builder changed no files")
    bad = [f for f in files if not ALLOWED.match(f) or f in LOCKED]
    if bad:
        reasons.append(f"changed files the builder may not touch: {bad[:6]}")
    lines = added_lines()
    hits = sorted({p for p in RISKY for x in lines if re.search(p, x)})
    if hits:
        reasons.append(f"new code uses risky calls: {hits}")
    hosts = sorted({h for x in lines for h in re.findall(r"https?://([^/\s\"'`)]+)", x) if not host_ok(h)})
    if hosts:
        review.append(f"loads data from hosts outside GitHub and nflverse: {hosts}")
    types = {t for x in lines for t in re.findall(r"""f["']([a-z][a-z0-9_]*):\{""", x)}
    if not types:
        reasons.append("could not find the new card's id in the code, so its appearance cannot be checked")
    for f in files:
        if f.endswith(".py") and Path(f).exists():
            code, log = sh(sys.executable, "-m", "py_compile", f)
            if code:
                reasons.append(f"{f} does not compile: {log.strip()[-160:]}")
    if Path("site/app.js").exists():
        code, log = sh("node", "--check", "site/app.js")
        if code:
            reasons.append(f"site/app.js has a syntax error: {log.strip()[-160:]}")
    if not reasons:
        build(["--synthetic", "--week", "12"], "Synthetic", types, reasons, notes)
    if not reasons:
        build([], "Real-data", types, reasons, notes)
    ok = not reasons
    res = {"ok": ok, "auto": ok and not review, "reasons": reasons + review, "types": sorted(types), "notes": notes}
    Path("/tmp/gate.json").write_text(json.dumps(res, indent=1))
    head = ("All checks passed: merging." if res["auto"] else
            "Checks passed, but this needs your review before merging:" if ok else "Not merged. The checks found:")
    md = [f"**Auto-merge checks.** {head}"] + [f"- {r}" for r in res["reasons"]]
    if notes:
        md += ["", "Details:"] + [f"- {n}" for n in notes]
    Path("/tmp/gate.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
