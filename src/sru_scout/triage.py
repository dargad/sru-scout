"""Turns collected facts into an attention level plus ordered, linked findings."""

from __future__ import annotations

import re

from sru_scout.models import LEVELS, AutopkgtestResult, BugReview, Finding, IssueReview, SeriesStatus
from sru_scout.pending import REPORT_URL

# pending-sru flag -> (level, explanation)
_PENDING_FLAGS = {
    "verification-failed": ("engineer-attention", "Engineer needs to investigate and fix: verification failed"),
    "block-proposed": ("blocked", "SRU team needs to resolve the block: tagged block-proposed, double-check before release"),
    "incomplete": ("engineer-attention", "Engineer needs to update the bug: bug is Incomplete"),
    "removal-candidate": ("engineer-attention", "Engineer needs to verify the fix: candidate for removal from -proposed (no verification)"),
    "verified": ("review", "SRU team needs to review for release: verified, can be released"),
    "messages": ("review", "Sponsor needs to review new comments since it was accepted in -proposed"),
    "broken": ("review", "Sponsor needs to investigate: listed as duplicate/inaccessible"),
}
MIN_PROPOSED_DAYS = 7

# Tag-based blockers already covered by the corresponding pending-sru flag: (flag, blocker summary prefix)
_TAG_DUPLICATES = (("verification-failed", "Verification failed"), ("block-proposed", "Release blocked by SRU team"))

# Excuse lines that need someone to fix the upload rather than wait
_MIGRATION_PROBLEM = re.compile(r"missing build|Impossible Depends|cannot depend on|unsatisfiable|uninstallable", re.I)


def _worst(*levels: str) -> str:
    return min(levels, key=LEVELS.index)


def _shorten(text: str, limit: int = 200) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _tests(results: list[AutopkgtestResult], limit: int = 5) -> str:
    archs: dict[str, list[str]] = {}
    for r in results:
        archs.setdefault(r.test, []).append(r.arch)
    names = [f"{test} ({', '.join(a)})" for test, a in archs.items()]
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def _patch_has_version(title: str, version: str) -> bool:
    if not version:
        return False
    title = re.sub(r"\.(debdiff|diff|patch)$", "", title, flags=re.I)
    return version in re.split(r"[\s_/=]+", title)


def classify_bug(bug: BugReview) -> None:
    """Fill bug.level, bug.findings (worst first) and bug.attention_reasons in place."""
    found: list[Finding] = []
    level = "ready"

    def flag(new_level: str, text: str, url: str = "") -> None:
        nonlocal level
        level = _worst(level, new_level)
        found.append(Finding(new_level, text, url))

    def finish() -> None:
        bug.level = level
        bug.findings = sorted(found, key=lambda f: LEVELS.index(f.level))  # stable: keeps discovery order
        bug.attention_reasons = [f.text for f in bug.findings]

    if not bug.accessible:
        flag("engineer-attention", f"Engineer needs to investigate access to the Launchpad bug: {bug.error or 'not accessible (private?)'}", bug.url)
        finish()
        return

    uploaded = {p.series for p in bug.pending} | {q.series for q in bug.queued}
    pending = [s for s in bug.series if s.pending]
    to_upload = [s for s in pending if s.series not in uploaded]
    committed = [s for s in bug.series if s.status == "Fix Committed" and not s.eol]
    to_verify = [t for t in bug.tags if t.startswith("verification-needed-")]
    if not to_verify and "verification-needed" in bug.tags:
        to_verify = ["verification-needed"]
    if bug.series and not pending and not committed and not bug.pending and not to_verify:
        found.append(Finding("done", "All series are Fix Released or closed", bug.url))
        level = "done"
        finish()
        return
    if not bug.series:
        flag("engineer-attention", "Engineer needs to add or identify Ubuntu package tasks: bug has no Ubuntu package tasks", bug.url)

    def verification_tag(*names: str) -> str | None:
        tag = next((t for t in to_verify if t.removeprefix("verification-needed-") in names), None)
        if tag:
            to_verify.remove(tag)
        return tag

    for p in bug.pending:
        age = f", {p.days} days" if p.days is not None else ""
        where = f"{p.package} {p.version} in {p.series}-proposed{age}"
        report_url = f"{REPORT_URL}#{p.series}"
        for name in p.flags:
            if name in _PENDING_FLAGS:
                message = _PENDING_FLAGS[name][1]
                if name == "verified" and (p.days is None or p.days < MIN_PROPOSED_DAYS):
                    message = "SRU team needs to review after the minimum aging period: verified, but must remain in -proposed for at least 7 days"
                    if p.days is None:
                        message += " (age unknown)"
                    else:
                        message += f" ({p.days} days elapsed)"
                flag(_PENDING_FLAGS[name][0], f"{message}: {where}", report_url)
        if p.builds_not_ok:
            flag("engineer-attention", f"Engineer needs to investigate and fix builds: {where}: builds not OK ({', '.join(p.builds_not_ok)})", report_url)
        if not p.flags:
            if tag := verification_tag(p.series):
                flag("engineer-attention", f"Engineer needs to verify the fix: {where}: verification needed ({tag})", bug.url)
            else:
                found.append(Finding("ready", f"{where}: awaiting verification", report_url))
        task = next((s for s in bug.series if s.series == p.series), None)
        if task and task.pending:
            flag("review", f"Engineer needs to check and update the LP task: LP task for {p.series} is '{task.status}' although {where}", task.url)

    in_proposed = {p.series for p in bug.pending}
    names = []
    for s in committed:
        if s.series in in_proposed:
            continue
        if tag := verification_tag(s.series, s.codename):
            flag("engineer-attention", f"Engineer needs to verify the fix: Fix Committed in {s.series}: verification needed ({tag})", bug.url)
        else:
            names.append(s.series)
    if names:
        found.append(Finding("ready", f"Fix Committed: {', '.join(names)}", bug.url))
    for tag in to_verify:
        flag("engineer-attention", f"Engineer needs to verify the fix: Verification needed ({tag})", bug.url)
    # Nothing to do until the SRU team accepts it into -proposed.
    for q in bug.queued:
        found.append(Finding("ready", f"{q.package} {q.version} in the {q.series} upload queue ({q.status}), awaiting SRU team review", q.url))

    for e in bug.excuses:
        codename = next((s.codename for s in bug.series if s.series == e.series and s.codename), e.series)
        where = f"{e.package} {e.new_version} in {codename}-proposed"
        for bug_id in e.block_bugs:
            flag("blocked", f"SRU team needs to resolve the migration block: {where}: migration blocked as requested in LP: #{bug_id}", f"https://bugs.launchpad.net/bugs/{bug_id}")
        if e.regressions:
            flag("engineer-attention", f"Engineer needs to investigate and resolve autopkgtest regressions: {where}: autopkgtest regressions: {_tests(e.regressions)}", e.url)
        problems = [t for t in e.issues + e.info if _MIGRATION_PROBLEM.search(t)]
        if problems:
            more = f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""
            flag("engineer-attention", f"Engineer needs to investigate and resolve migration issues: {where}: {_shorten(problems[0])}{more}", e.url)
        if e.tests_running and not e.regressions:
            found.append(Finding("ready", f"{where}: {e.tests_running} autopkgtest(s) still running", e.url))

    if any(s.series == "devel" for s in to_upload) and len(bug.series) > 1:
        flag("review", "Engineer needs to address the development release: Development release is not fixed yet", bug.url)

    if (to_upload or not bug.series) and not bug.has_sru_template:
        flag("engineer-attention", "Engineer needs to complete the SRU template ([Impact], [Test Plan], [Where problems could occur])", bug.url)

    artifacts = [(p.title, p.series, p.lint, p.web_url) for p in bug.patches]
    artifacts += [
        (f"merge proposal {mp.web_url.rsplit('/', 1)[-1]} ({mp.target.replace('refs/heads/', '') or '?'})", [mp.series] if mp.series else [], mp.lint, mp.web_url)
        for mp in bug.merge_proposals
    ]
    # A queue entry is package-wide. Treat a patch as uploaded only when its
    # title identifies the queued version for every active target series.
    active = [s for s in bug.series if not s.closed and not s.eol and s.status != "Fix Released"]

    def relevant(series: list[str], include_proposed: bool = False) -> list[SeriesStatus]:
        return [
            s for s in active
            if (include_proposed or s.series not in in_proposed)
            and (not series or s.series in series or s.codename in series)
        ]

    def queued_for_series(patch: Patch, series: SeriesStatus) -> bool:
        return any(
            q.series == series.series and _patch_has_version(patch.title, q.version)
            for q in bug.queued
        )

    queued_patches = {
        (patch.title, patch.web_url)
        for patch in bug.patches
        if (targets := relevant(patch.series)) and all(queued_for_series(patch, s) for s in targets)
    }

    if to_upload or not bug.series:
        if not artifacts:
            names = ", ".join(s.series for s in to_upload) or "the pending series"
            flag("engineer-attention", f"Engineer needs to prepare fixes/patches for {names}: No patches or merge proposals found", bug.url)
        else:
            unattributed = any(not series for _, series, _, _ in artifacts)
            covered = {s for _, series, _, _ in artifacts for s in series}
            if not unattributed:
                missing = [s.series for s in to_upload if s.series != "devel" and s.series not in covered]
                if missing:
                    flag("engineer-attention", f"Engineer needs to prepare fixes/patches: No patch/MP identified for: {', '.join(missing)}", bug.url)

    def historical_artifact(series: list[str]) -> bool:
        if not series:
            return False
        for name in series:
            tasks = [s for s in bug.series if name in (s.series, s.codename)]
            if not tasks or any(s.status != "Fix Released" and not s.closed and not s.eol for s in tasks):
                return False
        return True

    for name, series, lint, url in artifacts:
        if historical_artifact(series):
            continue
        if lint is None:
            continue
        patch_queued = (name, url) in queued_patches
        if not lint.ran:
            if not patch_queued:
                flag("sponsor-attention", f"Sponsor needs to run or investigate sru-lint on {name}: {lint.error}", url)
        elif lint.count("error"):
            flag("engineer-attention", f"Engineer needs to fix sru-lint errors: sru-lint: {lint.count('error')} error(s) in {name}", url)
        elif lint.count("warning") and not patch_queued:
            flag("review", f"Sponsor needs to review sru-lint warnings: sru-lint: {lint.count('warning')} warning(s) in {name}", url)

    reported_by_pending = {f for p in bug.pending for f in p.flags}
    resolved = [b for b in bug.blockers if b.maybe_resolved]
    for b in bug.blockers:
        if b.maybe_resolved:
            continue
        if b.source == "tag" and any(
            flag_name in reported_by_pending and b.summary.startswith(prefix) for flag_name, prefix in _TAG_DUPLICATES
        ):
            continue
        if b.source == "tag" and b.summary.startswith("Release blocked by SRU team"):
            action = "SRU team needs to resolve the release block"
        else:
            action = "Engineer needs to review and address"
        flag("blocked" if b.severity == "blocker" else "engineer-attention", f"{action}: {b.summary}", b.url)
    if resolved:
        flag(
            "review",
            f"Sponsor needs to skim comments to confirm: {len(resolved)} earlier concern(s) in comments look resolved by later comments",
            resolved[0].url,
        )

    for patch in bug.patches:
        targets = relevant(patch.series)
        remaining = [s for s in targets if not queued_for_series(patch, s)]
        if (remaining or not bug.series) and (patch.title, patch.web_url) not in queued_patches:
            names = ", ".join(dict.fromkeys(s.series for s in remaining)) or ", ".join(patch.series) or "unknown series"
            if patch.lint and patch.lint.ran and patch.lint.count("error"):
                action = "review the patch after the engineer fixes the sru-lint errors"
            elif any(s.series in uploaded for s in remaining):
                action = "review the patch and check whether its version is in the upload queue; upload if still needed"
            else:
                action = "review and upload the patch"
            flag("sponsor-attention", f"Sponsor needs to {action}: {patch.title} ({names})", patch.web_url)
    for mp in bug.merge_proposals:
        targets = relevant([mp.series] if mp.series else [], include_proposed=mp.status == "Needs review")
        if (not targets and bug.series) or mp.status in ("Rejected", "Work in progress", "Superseded"):
            continue
        names = ", ".join(dict.fromkeys(s.series for s in targets)) or mp.series or "unknown series"
        if mp.status in ("Needs review", ""):
            action = "review merge proposal"
            if mp.lint and mp.lint.ran and mp.lint.count("error"):
                action += " after the engineer fixes the sru-lint errors"
            flag("sponsor-attention", f"Sponsor needs to {action} for {names}; check whether the fix is already uploaded", mp.web_url)
        elif not bug.series or any(s.series not in uploaded for s in targets):
            action = "review the merge proposal after the engineer fixes the sru-lint errors" if mp.lint and mp.lint.ran and mp.lint.count("error") else "review and upload the merge proposal"
            flag("sponsor-attention", f"Sponsor needs to {action} for {names}", mp.web_url)

    if not found:
        linted = any(lint is not None for _, _, lint, _ in artifacts)
        found.append(
            Finding(
                "ready",
                "Patches pass sru-lint and no blockers detected" if linted else "No blockers detected (sru-lint not run)",
            )
        )
    finish()


def classify_issue(issue: IssueReview) -> None:
    if not issue.bugs:
        issue.level = "engineer-attention"
        issue.reasons = ["Engineer needs to add or identify a Launchpad bug: No Launchpad bug could be found in the Jira card"]
        return
    issue.level = _worst(*(b.level for b in issue.bugs))
    issue.reasons = [
        f"{b.label} ({b.package or '?'}): {r}" for b in issue.bugs if b.level == issue.level for r in b.attention_reasons
    ]
