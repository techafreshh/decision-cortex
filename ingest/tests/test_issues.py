"""Offline tests for the ``rust-lang/rust`` issue harvest build step.

No network, no FalkorDB, no LLM: ``extract_refs`` scans plain dicts and the
fetch/join path runs against a stub client, so these run in offline CI.
"""

from __future__ import annotations

from ingest import issues
from ingest.issues import IssueRow


def _rfc(rfc: int, body: str = "", content: str | None = None) -> dict:
    return {"rfc": rfc, "body": body, "content": content}


def test_extract_refs_collects_both_spellings() -> None:
    records = [
        _rfc(100, body="See rust-lang/rust#623 for the tracking issue."),
        _rfc(200, content="Blocked on rust-lang/rust/issues/4242 and rust-lang/rust/pull/99."),
        _rfc(300, body="Duplicate rust-lang/rust#623 mention."),
    ]

    assert issues.extract_refs(records) == {99: [200], 623: [100, 300], 4242: [200]}


def test_extract_refs_ignores_non_positive_and_non_rust_paths() -> None:
    records = [
        _rfc(100, body="rust-lang/rust#0 is not an issue."),
        _rfc("x", body="rust-lang/rust#623 without a numeric rfc."),
        _rfc(200, body="rust-lang/rfcs#623 is the wrong repo."),
    ]

    assert issues.extract_refs(records) == {}


def test_extract_refs_caps_at_issue_limit(monkeypatch) -> None:
    monkeypatch.setattr(issues, "ISSUE_LIMIT", 2)
    records = [_rfc(100, body="rust-lang/rust#3 rust-lang/rust#1 rust-lang/rust#2")]

    assert issues.extract_refs(records) == {1: [100], 2: [100]}


def test_build_rows_drops_unfetched_numbers() -> None:
    refs = {623: [100, 300], 4242: [200]}
    fetched = {623: {"number": 623, "title": "T", "created_at": "2015-01-01T00:00:00Z"}}

    rows = issues.build_rows(refs, fetched)

    assert rows == [
        IssueRow(rfc=100, number=623, title="T", ts="2015-01-01T00:00:00Z"),
        IssueRow(rfc=300, number=623, title="T", ts="2015-01-01T00:00:00Z"),
    ]
