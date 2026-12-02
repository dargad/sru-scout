"""Optional LLM pass over review comments (any OpenAI-compatible chat completions endpoint)."""

from __future__ import annotations

import json
import os
import re

import requests

from sru_scout.http import make_session
from sru_scout.models import Blocker, BugReview, Comment

MAX_CHARS = 12000
MAX_DESCRIPTION_CHARS = 12000
TRUNCATED = "[... truncated by sru-scout ...]"

PROMPT = """You assist an Ubuntu SRU (Stable Release Update) reviewer.
Below are the current description of a Launchpad bug, then its comments and merge proposal comments, oldest first.
The comment transcript may be truncated at the start.
Text marked "[... truncated by sru-scout ...]" was omitted for length; never infer that omitted information is missing.
Use the supplied current task, queue, pending-SRU and merge proposal statuses rather than inferring them from old comments.
Queue and pending-SRU entries identify package uploads, which may contain unrelated changes.
List only actionable issues that currently block, or may block, progress on the affected stable series.
For a series not yet accepted into -proposed, missing acceptance or -proposed verification is a future step, not an engineer blocker.
Do not question whether the development fix is released when its current task is Fix Released.
Do not report old lint or version issues on a released series.
Ignore issues that later comments show were resolved.
Do not report on the presence of the SRU template; that is checked separately.
Describe the specific action needed and the affected series or artifact when the evidence supports it.
For example, identify an already-used upload version and ask the engineer to revise the patch when the evidence shows a conflict.
Do not assume a queued package upload contains this bug's change or that its version conflicts without evidence.
Reply with a JSON array only; each item:
{"severity": "blocker" | "concern", "summary": "<one sentence>", "comment_url": "<url or empty>"}
Reply [] if nothing blocks the release."""


class LLMAnalyzer:
    def __init__(self, url: str, model: str, api_key: str = "", session: requests.Session | None = None) -> None:
        self.url = url
        self.model = model
        self.session = session or make_session()
        if api_key:
            self.session.headers["Authorization"] = f"Bearer {api_key}"

    @classmethod
    def from_env(cls) -> LLMAnalyzer | None:
        url = os.environ.get("SRU_SCOUT_LLM_URL")
        model = os.environ.get("SRU_SCOUT_LLM_MODEL")
        if not url or not model:
            return None
        return cls(url, model, os.environ.get("SRU_SCOUT_LLM_API_KEY", ""))

    def analyze(self, bug: BugReview, comments: list[Comment], description: str = "") -> list[Blocker]:
        # Message #0 is the original description; the current (possibly edited) one is passed separately.
        if comments and comments[0].source == "bug":
            comments = comments[1:]
        transcript = []
        for c in comments + [mc for mp in bug.merge_proposals for mc in mp.comments]:
            vote = f" [vote: {c.vote}]" if c.vote else ""
            transcript.append(f"--- {c.author} {c.date}{vote} {c.url}\n{c.body.strip()}")
        text = "\n".join(transcript)[-MAX_CHARS:]
        description = description.strip()
        if len(description) > MAX_DESCRIPTION_CHARS:
            half = MAX_DESCRIPTION_CHARS // 2
            description = f"{description[:half]}\n{TRUNCATED}\n{description[-half:]}"
        template = "present" if bug.has_sru_template else "missing or incomplete"
        facts = {
            "tasks": [
                {"package": s.package, "series": s.series, "codename": s.codename, "status": s.status, "eol": s.eol}
                for s in bug.series
            ],
            "pending_sru": [
                {"package": p.package, "series": p.series, "version": p.version, "flags": p.flags}
                for p in bug.pending
            ],
            "upload_queue": [
                {"package": q.package, "series": q.series, "version": q.version, "status": q.status}
                for q in bug.queued
            ],
            "merge_proposals": [
                {"url": mp.web_url, "series": mp.series, "status": mp.status} for mp in bug.merge_proposals
            ],
        }
        resp = self.session.post(
            self.url,
            json={
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": PROMPT},
                    {
                        "role": "user",
                        "content": f"Bug: {bug.title}\nTags: {', '.join(bug.tags)}\nSRU template: {template}\n\n"
                        f"=== Current collected status ===\n{json.dumps(facts)}\n\n"
                        f"=== Description ===\n{description}\n\n=== Comments ===\n{text}",
                    },
                ],
            },
            timeout=120,
        )
        resp.raise_for_status()
        return parse_reply(resp.json()["choices"][0]["message"]["content"], bug.url)


def parse_reply(content: str, default_url: str) -> list[Blocker]:
    match = re.search(r"\[.*\]", content, re.S)
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    result = []
    for item in items:
        if not isinstance(item, dict) or not item.get("summary"):
            continue
        severity = "blocker" if item.get("severity") == "blocker" else "concern"
        result.append(Blocker(severity, str(item["summary"]), "llm", item.get("comment_url") or default_url))
    return result
