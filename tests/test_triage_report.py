from sru_scout.models import Blocker, BugReview, IssueReview, LintFinding, LintResult, MergeProposal, Patch, SeriesStatus
from sru_scout.report_html import render_html
from sru_scout.triage import classify_bug, classify_issue

def bug(series, patches=(), mps=(), blockers=(), **kw):
    b = BugReview(1, "https://bugs.launchpad.net/bugs/1", series=list(series), patches=list(patches),
                  merge_proposals=list(mps), blockers=list(blockers), **kw)
    classify_bug(b)
    return b


def lint(*sev):
    return LintResult("u", findings=[LintFinding("R", s, "m") for s in sev])


def test_all_released_or_closed_is_done():
    series = [SeriesStatus("noble", "Fix Released"), SeriesStatus("jammy", "Won't Fix"), SeriesStatus("devel", "Invalid")]
    assert bug(series).level == "done"


def test_fix_committed_is_ready():
    series = [SeriesStatus("noble", "Fix Released"), SeriesStatus("devel", "Fix Committed")]
    b = bug(series, has_sru_template=False)
    assert b.level == "ready" and [f.text for f in b.findings] == ["Fix Committed: devel"]


def test_fix_committed_with_verification_needed_tag_needs_engineer():
    from sru_scout.models import PendingEntry

    fixed = [SeriesStatus("noble", "Fix Committed"), SeriesStatus("jammy", "Fix Committed")]
    tags = ["verification-needed", "verification-needed-noble"]
    b = bug(fixed, tags=tags)
    assert b.level == "engineer-attention" and [f.text for f in b.findings] == [
        "Engineer needs to verify the fix: Fix Committed in noble: verification needed (verification-needed-noble)",
        "Fix Committed: jammy",
    ]
    b = bug(fixed[:1], pending=[PendingEntry(1, "noble", "pkg", "1.0", 2)], tags=tags)
    assert b.level == "engineer-attention" and [f.text for f in b.findings] == [
        "Engineer needs to verify the fix: pkg 1.0 in noble-proposed, 2 days: verification needed (verification-needed-noble)"
    ]
    assert bug(fixed, tags=["verification-done-noble"]).level == "ready"
    assert bug(fixed, tags=["verification-needed"]).level == "engineer-attention"
    released = [SeriesStatus("noble", "Fix Released")]
    assert bug(released, tags=["verification-needed-noble"]).level == "engineer-attention"


def test_all_queued_or_committed_is_ready():
    from sru_scout.models import QueuedUpload

    series = [SeriesStatus("noble", "In Progress"), SeriesStatus("jammy", "Fix Committed")]
    b = bug(series, queued=[QueuedUpload("noble", "pkg", "1.0", "Unapproved", "q")])
    assert b.level == "ready" and any("upload queue" in f.text for f in b.findings)
    issue = IssueReview("SI-1", "u", "s", bugs=[b])
    classify_issue(issue)
    assert "Unapproved queue" in render_html([issue])


def test_eol_pending_is_ignored():
    assert bug([SeriesStatus("focal", "Triaged", eol=True)]).level == "done"


def test_no_artifacts_needs_engineer():
    b = bug([SeriesStatus("noble", "In Progress")])
    assert b.level == "engineer-attention" and "No patches" in b.attention_reasons[0]


def test_clean_patch_waits_for_sponsor():
    p = Patch("fix", "w", "d", [], lint("info"))
    b = bug([SeriesStatus("noble", "In Progress")], [p])
    assert b.level == "sponsor-attention" and "review and upload the patch: fix (noble)" in b.findings[0].text


def test_lint_levels():
    series = [SeriesStatus("noble", "In Progress")]
    warned = bug(series, [Patch("p", "w", "d", [], lint("warning"))])
    assert warned.level == "sponsor-attention" and [f.level for f in warned.findings] == ["sponsor-attention", "review"]
    errors = bug(series, [Patch("p", "w", "d", [], lint("error"))])
    assert errors.level == "engineer-attention"
    assert any(f.level == "sponsor-attention" and "after the engineer fixes" in f.text for f in errors.findings)
    failed = LintResult("u", ran=False, error="boom")
    assert bug(series, [Patch("p", "w", "d", [], failed)]).level == "sponsor-attention"


def test_released_series_lint_does_not_block_pending_backports():
    series = [
        SeriesStatus("devel", "Fix Released", codename="tenacious"),
        SeriesStatus("tenacious", "Fix Released", codename="tenacious"),
        SeriesStatus("noble", "In Progress"),
    ]
    released = MergeProposal("old", "Merged", series="tenacious", lint=lint("error", "warning"))
    active = MergeProposal("new", "Needs review", series="noble", lint=lint())
    b = bug(series, mps=[released, active])
    assert b.level == "sponsor-attention"
    assert not any("sru-lint:" in f.text for f in b.findings)
    assert released.lint.count("error") == 1


def test_lint_errors_still_count_for_pending_or_unknown_series():
    series = [SeriesStatus("devel", "Fix Released", codename="tenacious"), SeriesStatus("noble", "In Progress")]
    for artifact in (
        Patch("mixed", "w", "d", ["tenacious", "noble"], lint("error")),
        Patch("unknown", "w", "d", [], lint("error")),
        MergeProposal("unknown", "Needs review", series="unknown", lint=lint("error")),
        MergeProposal("pending", "Merged", series="noble", lint=lint("error")),
    ):
        args = {"patches": [artifact]} if isinstance(artifact, Patch) else {"mps": [artifact]}
        assert bug(series, **args).level == "engineer-attention"


def test_lint_for_ambiguous_series_with_pending_task_is_not_ignored():
    series = [
        SeriesStatus("devel", "Fix Released", codename="tenacious", package="one"),
        SeriesStatus("tenacious", "In Progress", package="two"),
    ]
    mp = MergeProposal("mp", "Needs review", series="tenacious", lint=lint("error"))
    assert bug(series, mps=[mp]).level == "engineer-attention"


def test_blocker_beats_everything():
    b = bug([SeriesStatus("noble", "In Progress")], [Patch("p", "w", "d", [], lint("error"))], blockers=[Blocker("blocker", "nack", "comment")])
    assert b.level == "blocked"


def test_resolved_blocker_leaves_it_to_the_sponsor():
    p = Patch("p", "w", "d", [], lint())
    b = bug([SeriesStatus("noble", "In Progress")], [p], blockers=[Blocker("blocker", "nack", "comment", maybe_resolved=True)])
    assert b.level == "sponsor-attention" and [f.level for f in b.findings] == ["sponsor-attention", "review"]


def test_sponsor_is_asked_only_for_series_not_in_proposed():
    from sru_scout.models import PendingEntry

    series = [SeriesStatus("noble", "Fix Committed"), SeriesStatus("jammy", "In Progress")]
    b = bug(series, [Patch("p", "w", "d", [], lint())], pending=[PendingEntry(1, "noble", "pkg", "1.0", 2)])
    assert b.level == "sponsor-attention" and b.findings[0].text.endswith("p (jammy)")


def test_missing_series_coverage():
    series = [SeriesStatus("noble", "In Progress"), SeriesStatus("jammy", "In Progress")]
    attributed = bug(series, [Patch("p", "w", "d", ["noble"], lint())])
    assert attributed.level == "engineer-attention" and "jammy" in attributed.attention_reasons[0]
    unattributed = bug(series, [Patch("p", "w", "d", [], lint())])
    assert unattributed.level == "sponsor-attention"
    mp = bug(series, [Patch("p", "w", "d", ["noble"], lint())], [MergeProposal("m", "Needs review", series="jammy", lint=lint())])
    assert mp.level == "sponsor-attention"


def test_sponsor_review_is_reported_alongside_engineer_work():
    series = [SeriesStatus("noble", "In Progress"), SeriesStatus("jammy", "In Progress")]
    mp = MergeProposal("https://lp/mp", "Needs review", series="noble", lint=lint())
    b = bug(series, mps=[mp], has_sru_template=False)
    assert b.level == "engineer-attention"
    assert any("Engineer needs to" in f.text and "jammy" in f.text for f in b.findings)
    assert any("Engineer needs to" in f.text and "SRU template" in f.text for f in b.findings)
    assert any(f.level == "sponsor-attention" and "Sponsor needs to review" in f.text and f.url == mp.web_url
               for f in b.findings)


def test_queue_does_not_prove_a_proposal_or_patch_was_uploaded():
    from sru_scout.models import QueuedUpload

    series = [SeriesStatus("noble", "In Progress")]
    queued = [QueuedUpload("noble", "pkg", "1.0", "Unapproved", "q")]
    mp = MergeProposal("https://lp/mp", "Needs review", series="noble")
    b = bug(series, mps=[mp], queued=queued)
    assert b.level == "sponsor-attention"
    assert any("Sponsor needs to review" in f.text and f.url == mp.web_url for f in b.findings)
    b = bug(series, patches=[Patch("noble.debdiff", "patch", "d", ["noble"])], queued=queued)
    assert b.level == "sponsor-attention"
    assert any("Sponsor needs to" in f.text and "queue" in f.text for f in b.findings)


def test_patch_matching_queued_version_needs_no_sponsor_follow_up():
    from sru_scout.models import QueuedUpload

    series = [SeriesStatus("noble", "In Progress")]
    queued = [QueuedUpload("noble", "pkg", "1.0-1", "Unapproved", "q")]
    patch = Patch("pkg_1.0-1.debdiff", "patch", "d", ["noble"], lint("warning"))
    b = bug(series, patches=[patch], queued=queued)
    assert b.level == "ready"
    assert all(f.level == "ready" for f in b.findings)

    patch.title = "pkg_1.0-10.debdiff"
    b = bug(series, patches=[patch], queued=queued)
    assert b.level == "sponsor-attention"

    series = [SeriesStatus("noble", "In Progress"), SeriesStatus("jammy", "In Progress")]
    patch = Patch("pkg_1.0-1.debdiff", "patch", "d", ["noble", "jammy"])
    b = bug(series, patches=[patch], queued=queued)
    assert b.level == "sponsor-attention"
    assert any("jammy" in f.text for f in b.findings if f.level == "sponsor-attention")


def test_attention_findings_specify_an_actor_and_action():
    b = bug(
        [SeriesStatus("noble", "In Progress")],
        mps=[MergeProposal("mp", "Needs review", series="noble", lint=lint("warning"))],
        blockers=[Blocker("concern", "Version already used in upload queue", "llm")],
    )
    attention = [f for f in b.findings if f.level not in ("ready", "done")]
    assert attention and all(" needs to " in f.text for f in attention)
    assert any("Engineer needs to review and address" in f.text and "Version already used" in f.text for f in attention)


def test_unreviewed_proposal_remains_actionable_in_proposed():
    from sru_scout.models import PendingEntry

    series = [SeriesStatus("noble", "Fix Committed")]
    pending = [PendingEntry(1, "noble", "pkg", "1")]
    mp = MergeProposal("mp", "Needs review", series="noble")
    b = bug(series, mps=[mp], pending=pending)
    assert b.level == "sponsor-attention"
    assert any("Sponsor needs to review" in f.text and f.url == "mp" for f in b.findings)
    mp.status = "Approved"
    assert bug(series, mps=[mp], pending=pending).level == "ready"


def test_unreviewed_proposal_with_no_tasks_still_needs_sponsor():
    b = bug([], mps=[MergeProposal("mp", "Needs review", series="noble")])
    assert b.level == "engineer-attention"
    assert any(f.level == "sponsor-attention" and "noble" in f.text for f in b.findings)


def test_agent_collects_artifacts_even_when_package_is_queued():
    from unittest.mock import Mock

    from sru_scout.agent import SruAgent
    from sru_scout.launchpad import UbuntuSeries
    from sru_scout.models import QueuedUpload

    lp = Mock()
    lp.bug.return_value = {"description": "[Impact] [Test Plan] [Where problems could occur]"}
    lp.series_statuses.return_value = ("pkg", [SeriesStatus("noble", "In Progress", package="pkg")])
    lp.ubuntu_series.return_value = [UbuntuSeries("noble", "24.04", "Supported")]
    lp.queued_uploads.return_value = [QueuedUpload("noble", "pkg", "1", "Unapproved")]
    lp.comments.return_value = []
    lp.patches.return_value = []
    lp.merge_proposals.return_value = [MergeProposal("mp", "Needs review", series="noble")]
    result = SruAgent(lp).review_bug(1)
    assert result.level == "sponsor-attention"
    assert any(f.url == "mp" and "Sponsor needs to review" in f.text for f in result.findings)


def test_private_bug():
    assert bug([], accessible=False, error="private").level == "engineer-attention"


def test_issue_level_and_no_bug():
    issue = IssueReview("SI-1", "u", "s")
    classify_issue(issue)
    assert issue.level == "engineer-attention"
    issue.bugs = [bug([SeriesStatus("noble", "Fix Released")]), bug([SeriesStatus("noble", "In Progress")])]
    classify_issue(issue)
    assert issue.level == "engineer-attention"


def test_html_renders_and_escapes():
    p = Patch("<script>alert(1)</script>", "javascript:alert(1)", "d", ["noble"], lint("error"))
    b = bug([SeriesStatus("noble", "In Progress")], [p], mps=[MergeProposal("https://code.launchpad.net/m", "Needs review", votes=["a: Approve"])])
    issue = IssueReview("SI-1", "https://jira/SI-1", "Summary <b>", bugs=[b])
    classify_issue(issue)
    html = render_html([issue])
    assert "<script>alert(1)" not in html
    assert 'href="javascript:' not in html
    assert "sru-lint" in html and "LP: #1" in html
    assert "SI-1" not in html and "jira" not in html.lower()


def test_label_title_and_issue_reason_prefix():
    b = bug([SeriesStatus("noble", "In Progress")], package="foo", title="x" * 100)
    assert b.label == "LP: #1"
    assert len(b.short_title(20)) == 20 and b.short_title(20).endswith("…")
    issue = IssueReview("SI-1", "u", "s", bugs=[b])
    classify_issue(issue)
    assert all(r.startswith("LP: #1 (foo): ") for r in issue.reasons)


def test_progress_line_has_bug_number_package_and_title():
    from sru_scout.report_cli import progress_line

    b = bug([SeriesStatus("noble", "In Progress")], package="foo", title="[SRU] fix the thing")
    issue = IssueReview("SI-9", "u", "card", bugs=[b])
    classify_issue(issue)
    text = progress_line(3, 43, issue).plain
    assert text.startswith("[3/43] SI-9 ENGINEER")
    assert "LP: #1 (foo) [SRU] fix the thing" in text
    empty = IssueReview("SI-10", "u", "card summary")
    classify_issue(empty)
    assert "no Launchpad bug found" in progress_line(1, 1, empty).plain


def test_progress_line_description_only_when_not_done():
    from sru_scout.models import Blocker
    from sru_scout.report_cli import progress_line

    done = bug([SeriesStatus("noble", "Fix Released")], package="foo", title="t")
    issue = IssueReview("SI-1", "u", "s", bugs=[done])
    classify_issue(issue)
    assert "->" not in progress_line(1, 1, issue).plain

    p = Patch("p", "w", "d", [], lint("warning"))
    blocked = bug([SeriesStatus("noble", "In Progress")], [p], blockers=[Blocker("blocker", "NACK from reviewer", "comment")])
    issue = IssueReview("SI-2", "u", "s", bugs=[blocked])
    classify_issue(issue)
    # The worst reason comes first even though the lint warning was found earlier.
    assert "-> Engineer needs to review and address: NACK from reviewer" in progress_line(1, 1, issue).plain


def test_resolved_concerns_are_grouped_and_tag_duplicates_dropped():
    from sru_scout.models import PendingEntry

    p = Patch("p", "w", "d", [], lint())
    blockers = [Blocker("concern", f"c{i}", "comment", f"https://x/{i}", maybe_resolved=True) for i in range(5)]
    blockers.append(Blocker("concern", "Verification failed (verification-failed-noble)", "tag", "https://bug"))
    b = bug([SeriesStatus("noble", "Fix Committed")], [p], blockers=blockers)
    b.pending = [PendingEntry(1, "noble", "pkg", "1.0", 3, flags=["verification-failed"])]
    classify_bug(b)
    texts = [f.text for f in b.findings]
    assert sum("look resolved" in t for t in texts) == 1 and "5 earlier" in " ".join(texts)
    assert not any("verification-failed-noble" in t for t in texts)
    assert b.level == "engineer-attention"
    assert b.findings[0].level == "engineer-attention" and b.findings[0].url.startswith("https://static-reports")


def test_html_overview_and_details():
    p = Patch("fix.debdiff", "https://lp/a", "d", ["noble"], lint("error", "info"))
    b = bug([SeriesStatus("noble", "In Progress")], [p], title="Some title")
    done = bug([SeriesStatus("noble", "Fix Released")], title="Finished")
    done.bug_id = 2
    issue = IssueReview("SI-1", "https://jira/SI-1", "s", bugs=[b])
    finished = IssueReview("SI-2", "https://jira/SI-2", "s", bugs=[done])
    classify_issue(issue)
    classify_issue(finished)
    html = render_html([issue, finished])
    assert "Where to look" in html and html.count('id="bug-1"') == 1 and "Details" not in html
    assert html.count("LP: #1</a>") == 1  # one list: the bug appears once, in its foldable row
    summary = html[html.index('id="bug-1"'):html.index("</summary>")]
    assert "Some title" in summary and 'title="noble: In Progress">N</span>' in summary
    assert 'badge lvl engineer-attention">Engineer<' in html and '<span class="l">Sponsor</span>' in html
    assert 'title="noble: In Progress">N</span>' in html
    assert html.index('id="bug-1"') < html.index('id="bug-2"')  # done bugs close the same list
    assert 'class="card lvl done" id="bug-2"' in html and "done-list" not in html
    assert html.index("error") < html.index("info</span>")


def test_html_lists_each_bug_once_by_lp_number():
    first = bug([SeriesStatus("noble", "In Progress")], title="Shared bug")
    other = bug([SeriesStatus("noble", "In Progress")], title="Second bug")
    other.bug_id = 7
    a = IssueReview("SI-1", "https://jira/SI-1", "s", bugs=[first, other])
    b = IssueReview("SI-2", "https://jira/SI-2", "s", bugs=[first])
    classify_issue(a)
    classify_issue(b)
    html = render_html([a, b])
    assert html.count('id="bug-1"') == 1 and html.count('id="bug-7"') == 1
    assert "2 bug(s)" in html and "SI-" not in html


def test_release_chips_newest_first_and_coloured_by_status():
    from sru_scout.report_html import release_groups

    b = BugReview(1, "u", series=[
        SeriesStatus("jammy", "In Progress", version="22.04"),
        SeriesStatus("devel", "Fix Released", codename="stonking", version="26.10"),
        SeriesStatus("noble", "Fix Committed", version="24.04"),
        SeriesStatus("focal", "Won't Fix", version="20.04", eol=True),
    ])
    (group,) = release_groups(b)
    chips = group["chips"]
    assert group["package"] == "?"
    assert [c["letter"] for c in chips] == ["S", "N", "J", "F"]
    assert [c["cls"] for c in chips] == ["released", "committed", "progress", "closed eol"]
    assert chips[0]["title"] == "stonking (devel) 26.10: Fix Released"
    assert chips[3]["title"] == "focal 20.04: Won't Fix (EOL)"


def test_release_chips_collapse_devel_alias_per_component():
    from sru_scout.report_html import release_groups

    b = BugReview(1, "u", package="qemu, qemu-hwe", series=[
        SeriesStatus("devel", "In Progress", codename="tenacious", version="27.04", package="qemu"),
        SeriesStatus("tenacious", "Fix Committed", codename="tenacious", version="27.04", package="qemu"),
        SeriesStatus("devel", "In Progress", codename="tenacious", version="27.04", package="qemu-hwe"),
        SeriesStatus("tenacious", "Fix Released", codename="tenacious", version="27.04", package="qemu-hwe"),
    ])

    groups = release_groups(b)
    assert [group["package"] for group in groups] == ["qemu", "qemu-hwe"]
    assert [[c["letter"] for c in group["chips"]] for group in groups] == [["T"], ["T"]]
    assert [[c["cls"] for c in group["chips"]] for group in groups] == [["committed"], ["released"]]

    issue = IssueReview("SI-3", "u", "Multi-component fix", bugs=[b])
    classify_issue(issue)
    html = render_html([issue])
    summary = html.split('<summary class="row-grid">', 1)[1].split("</summary>", 1)[0]
    assert (
        '<span class="package-releases"> '
        '<span><code>qemu</code></span> '
        '<span class="release-chips"><span class="rel committed" title="tenacious 27.04: Fix Committed">T</span></span> '
        '<span><code>qemu-hwe</code></span> '
        '<span class="release-chips"><span class="rel released" title="tenacious 27.04: Fix Released">T</span></span>'
    ) in " ".join(summary.split())
