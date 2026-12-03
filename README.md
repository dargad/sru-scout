# sru-scout

Agent that reviews the Ubuntu SRU Jira board ([SI board 1017](https://warthogs.atlassian.net/jira/software/c/projects/SI/boards/1017)) and tells the reviewer where human attention is needed.

For every card it:

1. Finds the Launchpad bug(s) referenced by the card (summary, description, links, remote links, comments as a last resort). Cards without one are skipped.
2. Reads the per-series bug task status, pending-SRU report and package upload queues.
3. For active tasks it collects attached patches and linked merge proposals and runs `sru-lint check <url>` on each (patch attachment data, or the merge proposal preview diff). Lint results remain visible, but findings for artifacts attributed only to released, closed or EOL series do not affect triage.
4. For releases where the package may sit in -proposed, reads its entry on the proposed-migration excuses page (`https://ubuntu-archive-team.ubuntu.com/proposed-migration/<release>/update_excuses.html#<package>`): autopkgtest regressions, missing builds, uninstallable/impossible dependencies and migration block requests. Disable with `--no-excuses`.
5. Scans bug tags, bug comments, merge proposal comments, votes and status for blockers (rule based; optionally an LLM pass).
6. Classifies each bug (and card) as `blocked`, `engineer-attention`, `sponsor-attention`, `review`, `ready` or `done` and renders a CLI and/or HTML report. The HTML report is keyed by Launchpad bug number and lists each bug once; it contains no Jira references. Its overview keeps columns aligned and lets long package names and release badges wrap without separating a package from its releases.

## Setup

```sh
snap install --edge sru-lint        # required unless --no-lint
uv sync
export JIRA_EMAIL=you@canonical.com
export JIRA_API_TOKEN=...           # https://id.atlassian.com/manage-profile/security/api-tokens
```

Jira Cloud rejects anonymous queries on this site, so credentials are required for board access.
Launchpad is accessed anonymously: private bugs are reported as "not accessible".

## Usage

```sh
# whole board (cards not in a Done status category), CLI summary + HTML + JSON
uv run sru-scout review --html reports/sru.html --json reports/sru.json

# specific cards
uv run sru-scout review --issue SI-1234 --issue SI-1250 -v

# Launchpad bugs directly, no Jira credentials needed
uv run sru-scout review --bug 2172396 --html /tmp/x.html

# narrow the board with JQL
uv run sru-scout review --jql 'status = "In Review" ORDER BY updated DESC' --limit 20
```

Use `--fail-on-attention` to get exit code 1 when any card is blocked or needs engineer or sponsor attention (cron/CI).

### Levels

| Level | Meaning |
|-------|---------|
| `blocked` | Unresolved strong blocker: `block-proposed*` / `regression-*` tags, rejected/disapproved MP, NACK, FTBFS, autopkgtest regressions, migration blocked on request in a bug (excuses page) |
| `engineer-attention` (shown as *Engineer*) | The patch author / bug owner has to act: incomplete SRU template, no patch/MP for a pending series, sru-lint errors, reviewer change requests, verification failed (`verification-failed*` tag or comment), bug Incomplete, not verified in time or not building in -proposed, autopkgtest regressions / missing builds / uninstallable packages on the excuses page, inaccessible bug |
| `sponsor-attention` (shown as *Sponsor*) | A sponsor / uploader needs to review a patch or MP, check whether it has been uploaded, upload it when appropriate, or investigate an sru-lint failure. Separate engineer findings take priority in the overall level but do not hide sponsor actions. |
| `review` | sru-lint warnings, possibly-resolved concerns, development release not fixed yet (listed under `sponsor-attention` when a sponsor is needed anyway) |
| `ready` | Nothing to do right now, e.g. the fix is in -proposed awaiting verification |
| `done` | Every series task is Fix Released, closed or EOL, with no pending-SRU entry or outstanding verification tag |

Comment analysis is keyword based and deliberately conservative: it flags things for a human to read, it does not approve anything. A finding is marked "possibly resolved" when a later comment contains words like "fixed" or "updated".
Actionable findings name the responsible role and next step. Queue entries are package-wide; a patch is treated as uploaded only when its title identifies the exact queued version for every active target series. Otherwise, sponsors should check the upload before acting. Patch review status is not available from attachment metadata, so attached patches may require a sponsor to confirm their status.

### Optional LLM comment analysis

`--llm` sends the comment transcript to any OpenAI-compatible chat completions endpoint:

```sh
export SRU_SCOUT_LLM_URL=https://api.openai.com/v1/chat/completions
export SRU_SCOUT_LLM_MODEL=gpt-4o-mini
export SRU_SCOUT_LLM_API_KEY=...
```

The LLM receives current task, upload queue, pending-SRU and merge proposal statuses alongside the description and comments. It is instructed not to treat post-acceptance verification as a pre-upload blocker. The LLM output is added to the rule-based findings; failures are logged and ignored.

## Limitations

- Patches are attributed to series from their title and merge proposals from the target branch; if a patch cannot be attributed it is assumed to cover every pending series.
- The Jira board listing uses the agile API with the board's own filter; it could not be exercised against the live site without credentials (the tests use fixtures).

## Development

```sh
uv run python -m pytest -q
```
