"""Docs truth pass: notes must match the committed stance/concept/embeddings.

Offline conformance between the docs and the one real load,
``ingest.graph.payload_from_snapshot`` over ``snapshot/``: no FalkorDB, no
network, no key — the same collection rules as ``ingest/tests/test_graph.py``.
A doc claiming a committed artifact is absent (or quoting a drifted count)
fails the build instead of silently rotting.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from ingest import graph

_ROOT = Path(__file__).resolve().parents[2]
_SNAPSHOT = _ROOT / "snapshot"

# The notes reconciled by the truth pass, plus the two files verified clean.
_TOUCHED = [
    _ROOT / "docs" / "phase1-smoke.md",
    _ROOT / "docs" / "impact-timeline.md",
    _ROOT / "docs" / "graph-schema-notes.md",
    _ROOT / "docs" / "bring-your-own-corpus.md",
    _ROOT / "docs" / "README.md",
    _ROOT / "AGENTS.md",
    _ROOT / "README.md",
]

# Stale claims from before the stance/concept/embeddings artifacts committed.
# Matched against whitespace-normalised text so a line-wrap cannot hide one.
_BANNED = [
    "0 embeddings",
    "no enrichment",
    "Phase 2/3",
    "Phase-2/3",
    "no submission-README",
    "submission-README yet",
    "3,552 commits",
    "line 491",
    "(no rows",
    "multi-tenant",
    "upload flow",
    "import button",
    "upload endpoint",
    "28,483",
    "31,938",
]


def _normalised(path: Path) -> str:
    return re.sub(r"\s+", " ", path.read_text(encoding="utf-8"))


def _path_candidates(text: str) -> list[str]:
    candidates = re.findall(r"`((?:docs|snapshot|ingest|api|web|verification|infra)/[^`\s)]*?)`", text)
    candidates += re.findall(r"`(\.\./[^`\s)]*?)`", text)
    for target in re.findall(r"\[[^\]]*\]\(([^)\s]+)\)", text):
        cleaned = target.strip()
        if cleaned.startswith("<") and cleaned.endswith(">"):
            cleaned = cleaned[1:-1].strip()
        if not cleaned or "://" in cleaned or cleaned.startswith(("mailto:", "#")):
            continue
        candidates.append(cleaned)
    return candidates


def test_no_banned_stale_claims() -> None:
    for path in _TOUCHED:
        text = _normalised(path)
        for phrase in _BANNED:
            assert phrase not in text, f"{path.name} still claims {phrase!r}"


def _snapshot_rows(name: str) -> list[dict]:
    return [
        json.loads(line)
        for line in (_SNAPSHOT / name).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_counts_match_one_real_load() -> None:
    payload = graph.payload_from_snapshot(_SNAPSHOT)
    graph.validate_payload(payload)

    assert len(payload.nodes) == 29_719
    assert len(payload.edges) == 36_983

    types = Counter(edge.type for edge in payload.edges)
    assert types["OBJECTED"] == 594
    assert types["SUPPORTED"] == 1_241
    assert types["MODERATED"] == 869
    assert types["ABOUT"] == 1_111
    assert types["RELATES"] == 53
    assert types["EVIDENCED_BY"] == 26_998

    labels = Counter(node.label for node in payload.nodes)
    assert labels["Issue"] == 1_083

    assert len(_snapshot_rows("stances.jsonl")) == 2_704
    assert len(_snapshot_rows("concepts.jsonl")) == 1_111
    assert len(_snapshot_rows("relates.jsonl")) == 53
    assert len(_snapshot_rows("issues.jsonl")) == 1_177

    embedding_rows = _snapshot_rows("decision-embeddings.jsonl")
    assert embedding_rows[0]["model"] == "perplexity/pplx-embed-v1-0.6b"
    assert embedding_rows[0]["dimension"] == 1_024
    assert len(embedding_rows) - 1 == 2_309

    smoke = _normalised(_ROOT / "docs" / "phase1-smoke.md")
    for quoted in (
        "29,719",
        "36,983",
        "2309 embeddings",
        "594",
        "1,241",
        "869",
        "1,111",
        "53",
        "Concept 153",
        "Issue 1083",
        "1,177",
        "arielb1",
        "allocation / machine / traits-libstd",
    ):
        assert quoted in smoke, f"phase1-smoke.md missing quoted count {quoted!r}"

    submission = _normalised(_ROOT / "docs" / "README.md")
    assert "2,451 commits" in submission
    assert "29,719 nodes" in submission


def test_doc_links_resolve() -> None:
    # Local-only paths the docs rightly tell the reader to create.
    _LOCAL_ONLY = {"infra/.env"}
    missing: list[str] = []
    for path in _TOUCHED:
        text = path.read_text(encoding="utf-8")
        candidates = _path_candidates(text)
        for candidate in candidates:
            # A pytest node id (`...py::test_x`), not a file path.
            target = candidate.split("::")[0].split("#")[0].rstrip(".,;:")
            if not target or target.endswith("/") or target in _LOCAL_ONLY:
                continue
            resolved = _ROOT / target
            if not resolved.exists():
                sibling = path.parent / target
                resolved = sibling if sibling.exists() else resolved
            if not resolved.exists():
                missing.append(f"{path.name} -> {candidate}")
    assert not missing, f"unresolvable doc links: {sorted(missing)}"


def test_byoc_doc_records_dry_run() -> None:
    """The BYOC doc quotes its dry run consistently (graph name, out dir, counts)."""
    text = _normalised(_ROOT / "docs" / "bring-your-own-corpus.md")
    assert text.count("byoc_dryrun") >= 3
    assert text.count("/tmp/byoc-snapshot") >= 2
    assert text.count("zircote/adrscope") >= 2
    for quoted in ("228 nodes", "222 edges", "FALKORDB_GRAPH", "adr/madr"):
        assert quoted in text, f"bring-your-own-corpus.md missing {quoted!r}"


def test_paren_style_links_covered() -> None:
    text = (_ROOT / "README.md").read_text(encoding="utf-8")
    candidates = _path_candidates(text)
    assert "docs/mcp-notes.md" in candidates
    assert "docs/README.md" in candidates

    synthetic = (
        "see [site](https://example.com/x) and [mail](mailto:a@b.c)"
        " and [frag](#anchor) and [ok](docs/README.md)"
    )
    filtered = _path_candidates(synthetic)
    assert "docs/README.md" in filtered
    assert not any("example.com" in item for item in filtered)
    assert not any(item.startswith(("mailto:", "#")) for item in filtered)

    broken = _path_candidates("broken [x](docs/does-not-exist-34.md)")
    assert broken == ["docs/does-not-exist-34.md"]
    target = broken[0].split("::")[0].split("#")[0].rstrip(".,;:")
    assert not (_ROOT / target).exists()
