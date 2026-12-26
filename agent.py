#!/usr/bin/env python3
"""Sprite Triage Agent — an autonomous GitHub issue triager for Fly.io Hack-mas.

Runs inside a Fly.io Sprite. It reaches GitHub only through the Sprites
connector gateway (the Sprite never holds a GitHub token): the gateway URL
looks like http://sprite.internal/v1/gateway/github/<connection_id> and the
gateway attaches the stored credential. For local development it can also
talk to api.github.com directly with GITHUB_TOKEN.

What it does, on its own, every POLL_SECONDS:
  1. Lists open issues in the allowlisted repo (REPO=owner/name).
  2. Classifies each issue (bug / feature / question / docs), scores urgency,
     flags possible duplicates by title overlap, and flags stale issues.
  3. Acts: applies labels and posts ONE triage comment per issue (a hidden
     marker prevents repeats). DRY_RUN=1 (default) only reports, never writes.
  4. Serves a small dashboard on port 8080 with the queue and its last actions.

Stdlib only — no dependencies to install in the Sprite.
"""
import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

REPO = os.environ.get("REPO", "Erwinsp27/sprite-triage-agent")
GATEWAY = os.environ.get("GITHUB_GATEWAY_URL", "").rstrip("/")  # connector gateway base
TOKEN = os.environ.get("GITHUB_TOKEN", "")  # local dev only; unused in Sprite
DRY_RUN = os.environ.get("DRY_RUN", "1") != "0"
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "300"))
PORT = int(os.environ.get("PORT", "8080"))
MARKER = "<!-- sprite-triage-agent -->"

STATE = {"last_run": None, "queue": [], "actions": [], "error": None}
LOCK = threading.Lock()

RULES = [
    ("bug", r"\b(bug|error|crash|broken|fail|exception|500|tidak bisa|gagal|rusak)\b"),
    ("feature", r"\b(feature|request|add|support|please add|fitur|tambah|minta)\b"),
    ("question", r"\b(how|why|what|question|help|bagaimana|kenapa|apa)\b|\?"),
    ("docs", r"\b(docs|documentation|readme|typo|dokumentasi)\b"),
]
URGENT = r"\b(crash|security|down|outage|data loss|urgent|critical|keamanan|darurat)\b"
LABELS = {
    "bug": ("bug", "d73a4a"), "feature": ("enhancement", "a2eeef"),
    "question": ("question", "d876e3"), "docs": ("documentation", "0075ca"),
    "priority:high": ("priority:high", "b60205"),
    "possible-duplicate": ("possible-duplicate", "cfd3d7"),
    "stale": ("stale", "ededed"),
}


def api(method, path, body=None):
    base = GATEWAY or "https://api.github.com"
    req = urllib.request.Request(base + path, method=method)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "sprite-triage-agent")
    if TOKEN and not GATEWAY:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    data = json.dumps(body).encode() if body is not None else None
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, data=data, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def classify(issue):
    text = (issue["title"] + "\n" + (issue.get("body") or "")).lower()
    kind = next((k for k, pat in RULES if re.search(pat, text)), "question")
    labels = [LABELS[kind][0]]
    if re.search(URGENT, text):
        labels.append("priority:high")
    created = datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))
    age_days = (datetime.now(timezone.utc) - created).days
    if age_days >= 14:
        labels.append("stale")
    return kind, labels, age_days


def tokens(title):
    return set(re.findall(r"[a-z0-9]+", title.lower())) - {
        "the", "a", "an", "is", "to", "of", "in", "on", "and", "or"}


def find_duplicates(issues):
    dup = {}
    for i, a in enumerate(issues):
        for b in issues[i + 1:]:
            ta, tb = tokens(a["title"]), tokens(b["title"])
            if ta and tb and len(ta & tb) / min(len(ta), len(tb)) >= 0.6:
                dup.setdefault(a["number"], []).append(b["number"])
                dup.setdefault(b["number"], []).append(a["number"])
    return dup


def ensure_label(name):
    color = LABELS.get(name, (name, "ededed"))[1]
    try:
        api("POST", f"/repos/{REPO}/labels", {"name": name, "color": color})
    except Exception:
        pass  # already exists


def triage_once():
    actions = []
    issues = [i for i in api("GET", f"/repos/{REPO}/issues?state=open&per_page=50")
              if "pull_request" not in i]
    dups = find_duplicates(issues)
    queue = []
    for issue in issues:
        kind, labels, age = classify(issue)
        if issue["number"] in dups:
            labels.append("possible-duplicate")
        have = {l["name"] for l in issue.get("labels", [])}
        missing = [l for l in labels if l not in have]
        queue.append({"number": issue["number"], "title": issue["title"],
                      "kind": kind, "labels": labels, "age_days": age,
                      "duplicates": dups.get(issue["number"], []),
                      "url": issue["html_url"]})
        if missing:
            actions.append(f"#{issue['number']}: label {', '.join(missing)}")
            if not DRY_RUN:
                for l in missing:
                    ensure_label(l)
                api("POST", f"/repos/{REPO}/issues/{issue['number']}/labels",
                    {"labels": missing})
        comments = api("GET", f"/repos/{REPO}/issues/{issue['number']}/comments")
        if not any(MARKER in (c.get("body") or "") for c in comments):
            dup_txt = (f" Possible duplicate of "
                       + ", ".join(f"#{n}" for n in dups[issue['number']]) + "."
                       if issue["number"] in dups else "")
            body = (f"{MARKER}\n🤖 **Sprite Triage Agent**: classified as "
                    f"**{kind}**, labels: {', '.join(labels)}.{dup_txt} "
                    f"A human will take it from here — thanks for reporting!")
            actions.append(f"#{issue['number']}: triage comment ({kind})")
            if not DRY_RUN:
                api("POST", f"/repos/{REPO}/issues/{issue['number']}/comments",
                    {"body": body})
    with LOCK:
        STATE.update(last_run=datetime.now(timezone.utc).isoformat(),
                     queue=queue, actions=actions, error=None)
    return queue, actions


def loop():
    while True:
        try:
            triage_once()
        except Exception as e:  # keep the agent alive; surface on dashboard
            with LOCK:
                STATE["error"] = f"{type(e).__name__}: {e}"
        time.sleep(POLL_SECONDS)


def dashboard():
    with LOCK:
        s = dict(STATE)
    rows = "".join(
        f"<tr><td><a href='{q['url']}'>#{q['number']}</a></td><td>{q['title']}</td>"
        f"<td>{q['kind']}</td><td>{', '.join(q['labels'])}</td>"
        f"<td>{q['age_days']}d</td></tr>" for q in s["queue"])
    acts = "".join(f"<li>{a}</li>" for a in s["actions"]) or "<li>none</li>"
    mode = "DRY RUN (report only)" if DRY_RUN else "LIVE (labels + comments)"
    via = "Sprites connector gateway" if GATEWAY else "api.github.com (local dev)"
    return f"""<!doctype html><title>Sprite Triage Agent</title>
<h1>🤖 Sprite Triage Agent</h1>
<p>Autonomous GitHub issue triage for <b>{REPO}</b> · mode: {mode} · via {via}<br>
Last run: {s['last_run'] or 'pending'} · polls every {POLL_SECONDS}s
{'<br><b>Error:</b> ' + s['error'] if s['error'] else ''}</p>
<table border=1 cellpadding=6 cellspacing=0>
<tr><th>Issue</th><th>Title</th><th>Kind</th><th>Labels</th><th>Age</th></tr>{rows}</table>
<h2>Actions last run</h2><ul>{acts}</ul>
<form method=post action=/run><button>Run triage now</button></form>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = dashboard().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path == "/run":
            try:
                triage_once()
            except Exception as e:
                with LOCK:
                    STATE["error"] = f"{type(e).__name__}: {e}"
        self.send_response(303)
        self.send_header("Location", "/")
        self.end_headers()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=loop, daemon=True).start()
    print(f"Sprite Triage Agent on :{PORT} repo={REPO} dry_run={DRY_RUN}")
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
