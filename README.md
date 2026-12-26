# Sprite Triage Agent 🤖

An autonomous GitHub issue triager that lives in a [Fly.io Sprite](https://fly.io/hackmas)
and reaches GitHub **only through the Sprites connector gateway** — the Sprite
never holds a GitHub token. Built for Fly.io Hack-mas (26 Dec 2026 – 1 Jan 2027).

## The problem
Small repos drown in untriaged issues: bugs sit unlabelled, duplicates pile up,
urgent reports look the same as questions. Maintainers burn their first minutes
on every issue just sorting it.

## What the agent does (on its own)
Every 5 minutes it polls the repo's open issues through the GitHub connector and:
1. **Classifies** each issue — bug / feature / question / docs (English + Indonesian keywords).
2. **Scores urgency** — crash/security/outage language gets `priority:high`.
3. **Detects possible duplicates** by title overlap and cross-references them.
4. **Flags stale** issues (open ≥ 14 days).
5. **Acts**: applies the labels and posts one triage comment per issue
   (a hidden marker prevents repeats — it never spams).
6. **Reports**: a dashboard on port 8080 shows the queue and its last actions.

It's not a chatbot wrapper: nobody prompts it. It watches, decides, and acts.

## Connector
One GitHub OAuth connector, added in the Fly.io organization dashboard and
granted to this Sprite. Inside the Sprite, calls go to
`http://sprite.internal/v1/gateway/github/<connection_id>/repos/...`
with no Authorization header — the gateway attaches the stored credential.

## Run it
In a Sprite (Sprites 2):
```bash
REPO=owner/name \
GITHUB_GATEWAY_URL=http://sprite.internal/v1/gateway/github/<connection_id> \
DRY_RUN=0 python3 agent.py
```
Locally (direct API, for development):
```bash
REPO=owner/name GITHUB_TOKEN=... DRY_RUN=1 python3 agent.py
```
`DRY_RUN=1` (default) reports what it *would* do without writing anything.
Stdlib only — nothing to install.

## Safety
- Allowlist: it only ever touches the single repo in `REPO`.
- One comment per issue, ever (marker-checked). Labels only, never closes.
- Dry-run by default; going live is an explicit env change.
