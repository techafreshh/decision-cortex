"""Harvest the bounded ``rust-lang/rust`` issue sample as implementation evidence.

The Phase-1 loader provides the seam (``build_payload(issues=…)`` reads an
optional ``snapshot/issues.jsonl``, `docs/graph-schema-notes.md`), but the
sample itself is a corpus-derived harvest, as a one-command build step:

    GITHUB_TOKEN=<pat> python -m ingest.issues   # writes snapshot/issues.jsonl
    docker compose -f infra/docker-compose.yml up -d --build # seed-on-boot picks it up

The sample is **corpus-derived, not a recency slice**: it is exactly the
distinct ``rust-lang/rust`` issue numbers referenced in the committed RFC
bodies plus markdown (``rust-lang/rust#N`` and
``rust-lang/rust/issues|pull/N``), harvested once via GitHub REST for
``{title, ts}``. A recency slice (the N newest issues) would be unlinkable to
Decisions without keyword guessing and could fake implementation claims; the
corpus-derived set is reviewable and self-linking — each ``issues.jsonl`` row
carries its referencing ``rfc`` (one row per ``(rfc, number)`` pair), so the
loader needs no heuristic matching and no LLM.

The graph stays complete on RFCs alone: ``issues.jsonl`` is optional, an
absent file loads zero Issue nodes/edges, and the sample is committed so
seed-on-boot replays it at ≈ $0. Closed and open issues are both kept; state
is not recorded (no schema property for it).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ingest import snapshot_pipeline
from ingest.fetch_snapshot import API_ROOT, GitHubClient

SNAPSHOT_DIR = "snapshot"
RFCS_FILE = "rfcs.jsonl"
OUTPUT_FILE = "issues.jsonl"
DEFAULT_CACHE = ".snapshot-cache"

#: The sample is every distinct referenced number, ascending. The cap never
#: fires on the pinned corpus (~1.1k today); it bounds the harvest against the
#: 100k+ full issue tracker if references ever explode.
ISSUE_LIMIT = 1500

#: Issue references are spelled ``rust-lang/rust#N`` or with an explicit
#: ``issues``/``pull`` path segment.
_REF_RES = (
    re.compile(r"rust-lang/rust#(\d+)"),
    re.compile(r"rust-lang/rust/(?:issues|pull)/(\d+)"),
)


@dataclass(frozen=True, slots=True)
class IssueRow:
    """One artifact row: exactly what ``build_payload(issues=…)`` consumes."""

    rfc: int
    number: int
    title: str
    ts: str | None


def extract_refs(rfc_records: list[dict[str, Any]]) -> dict[int, list[int]]:
    """Map each referenced ``rust-lang/rust`` issue number to its RFCs.

    Scans each record's ``body`` plus ``content`` with the two reference
    patterns; numbers are deduplicated ints ``> 0``, RFC lists sorted, the
    mapping sorted by number and truncated to ``ISSUE_LIMIT``.
    """
    refs: dict[int, set[int]] = {}
    for record in rfc_records:
        rfc = record.get("rfc")
        if not isinstance(rfc, int):
            continue
        text = f"{record.get('body') or ''}\n{record.get('content') or ''}"
        for pattern in _REF_RES:
            for match in pattern.finditer(text):
                number = int(match.group(1))
                if number > 0:
                    refs.setdefault(number, set()).add(rfc)
    ordered = {
        number: sorted(rfcs) for number, rfcs in sorted(refs.items())[:ISSUE_LIMIT]
    }
    return ordered


def fetch_issues(
    numbers: list[int], client: GitHubClient
) -> dict[int, dict[str, Any]]:
    """Fetch one issue payload per number through the shared cached client."""
    fetched: dict[int, dict[str, Any]] = {}
    for number in numbers:
        payload = client.get(f"{API_ROOT}/repos/rust-lang/rust/issues/{number}")
        if isinstance(payload, dict):
            fetched[number] = payload
    return fetched


def build_rows(
    refs: dict[int, list[int]], fetched: dict[int, dict[str, Any]]
) -> list[IssueRow]:
    """Join references against fetched payloads into ``(number, rfc)`` rows.

    A number the API did not return (deleted, or never an issue) yields no
    row — linkage never guesses. Rows sort by ``(number, rfc)`` for stable
    committed bytes.
    """
    rows: list[IssueRow] = []
    for number in sorted(refs):
        payload = fetched.get(number)
        if payload is None:
            continue
        normalized = snapshot_pipeline.normalize_issue(payload, rfc=0)
        for rfc in sorted(refs[number]):
            rows.append(
                IssueRow(
                    rfc=rfc,
                    number=number,
                    title=normalized["title"],
                    ts=normalized["ts"],
                )
            )
    return sorted(rows, key=lambda row: (row.number, row.rfc))


def write_artifact(rows: list[IssueRow], out_dir: str = SNAPSHOT_DIR) -> Path:
    """Write ``issues.jsonl`` deterministically: sorted, stable bytes."""
    path = Path(out_dir) / OUTPUT_FILE
    ordered = sorted(rows, key=lambda row: (row.number, row.rfc))
    path.write_text(
        snapshot_pipeline.render_jsonl(
            [
                {"rfc": row.rfc, "number": row.number, "title": row.title, "ts": row.ts}
                for row in ordered
            ]
        ),
        encoding="utf-8",
    )
    return path


def harvest(
    snapshot_dir: str = SNAPSHOT_DIR,
    *,
    cache_dir: str = DEFAULT_CACHE,
    token: str,
    limit: int | None = None,
) -> list[IssueRow]:
    """Extract refs from ``rfcs.jsonl``, fetch them, and join them into rows."""
    records = snapshot_pipeline.read_jsonl(Path(snapshot_dir) / RFCS_FILE)
    refs = extract_refs(records)
    numbers = sorted(refs)
    if limit is not None:
        numbers = numbers[:limit]
    client = GitHubClient(token, cache_dir)
    return build_rows(refs, fetch_issues(numbers, client))


def main(argv: list[str] | None = None) -> int:
    """The ``python -m ingest.issues`` entrypoint."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--snapshot-dir", default=SNAPSHOT_DIR)
    parser.add_argument("--cache", default=DEFAULT_CACHE)
    parser.add_argument(
        "--limit", type=int, default=None, help="fetch only the first N issues (smoke)"
    )
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        parser.error("GITHUB_TOKEN (or GH_TOKEN) must be set")

    started = time.monotonic()
    rows = harvest(
        args.snapshot_dir, cache_dir=args.cache, token=token, limit=args.limit
    )
    path = write_artifact(rows, args.snapshot_dir)
    for record in snapshot_pipeline.read_jsonl(path):
        snapshot_pipeline.validate_issue(record)
    print(
        f"issues: wrote {len(rows)} rows to {path} "
        f"in {time.monotonic() - started:.0f}s",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
