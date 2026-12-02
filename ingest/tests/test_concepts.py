"""Offline tests for the concept-derivation build step.

The classification seam (`concepts._classify_call`) is substituted with canned
responses, so no HTTP call and no API key are needed; the tests pin the RFC
scoping, the strict no-guess policy, the retry behavior, the canonicalization,
the RELATES rule, and the artifact shape the loader's `build_payload` consumes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from api import llm
from ingest import concepts
from ingest.concepts import ConceptInput, ConceptRow, RelateRow


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    with llm._ledger_lock:
        llm._ledger.clear()
    yield
    with llm._ledger_lock:
        llm._ledger.clear()


@pytest.fixture()
def snapshot(tmp_path: Path) -> Path:
    (tmp_path / "rfcs.jsonl").write_text(
        json.dumps({
            "rfc": 2394, "title": "async/await notation",
            "status": "merged", "labels": ["A-async-await", "A-syntax"],
            "content": "# async await\nErgonomic asynchronous IO.\n",
        })
        + "\n"
        + json.dumps({
            "rfc": 7, "title": "old proposal",
            "status": "merged", "labels": ["A-syntax"],
            "content": None,
        })
        + "\n"
        + json.dumps({
            "rfc": 50, "title": "rejected one",
            "status": "rejected", "labels": ["A-macros"],
            "content": None,
        })
        + "\n",
        encoding="utf-8",
    )
    return tmp_path


def payload(entries: list[dict[str, object]]) -> str:
    return json.dumps({"concepts": entries})


def test_load_inputs_scopes_to_merged_rfcs_by_default(snapshot: Path) -> None:
    assert [unit.rfc for unit in concepts.load_inputs(str(snapshot))] == [7, 2394]


def test_load_inputs_covers_every_rfc_status_in_all_mode(
    snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONCEPTS_STATUSES", "all")

    assert [unit.rfc for unit in concepts.load_inputs(str(snapshot))] == [7, 50, 2394]


def test_load_inputs_carries_bounded_title_prefix_text(snapshot: Path) -> None:
    (unit,) = [unit for unit in concepts.load_inputs(str(snapshot)) if unit.rfc == 2394]

    assert unit.title == "async/await notation"
    assert unit.text.startswith("async/await notation")
    assert len(unit.text) <= len(unit.title) + 2 + concepts.CONTENT_CHAR_LIMIT


def test_canonical_key_slugifies_and_dedupes() -> None:
    assert concepts.canonical_key("Async/Await!") == "async-await"
    assert concepts.canonical_key("  trait   objects  ") == "trait-objects"
    assert concepts.canonical_key("C++ interop") == "c-interop"
    assert concepts.canonical_key("!!!") == ""
    assert concepts.canonical_key("a--b") == "a-b"


def test_classify_batch_caps_per_rfc_and_canonicalizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    units = [ConceptInput(2394, "async/await notation", "async await text")]

    def fake_call(model: str, prompt: str) -> llm._CallTrace:
        entries = [
            {"rfc": 2394, "name": "Async Await", "confidence": 0.95},
            {"rfc": 2394, "name": "async-await", "confidence": 0.9},
            {"rfc": 2394, "name": "Futures", "confidence": 0.8},
            {"rfc": 2394, "name": "Syntax", "confidence": 0.7},
            {"rfc": 2394, "name": "Effects", "confidence": 0.6},
            {"rfc": 9999, "name": "Elsewhere", "confidence": 0.99},
            {"rfc": 2394, "name": "   ", "confidence": 0.9},
        ]
        return llm._CallTrace(
            model=model, input_digest="d", content=payload(entries),
            latency_ms=10, cost_usd=0.001,
        )

    monkeypatch.setattr(concepts, "_classify_call", fake_call)

    rows = concepts.classify_batch(units)

    # Cap 3 by confidence; the duplicate slug and the blank/foreign verdicts drop.
    assert rows == [
        ConceptRow(2394, "async-await", "async await"),
        ConceptRow(2394, "futures", "futures"),
        ConceptRow(2394, "syntax", "syntax"),
    ]
    assert len(llm.ledger_records()) == 1
    assert llm.ledger_records()[0].cost_usd == pytest.approx(0.001)


def test_classify_batch_drops_unslugifiable_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    units = [ConceptInput(7, "old proposal", "old proposal")]

    def fake_call(model: str, prompt: str) -> llm._CallTrace:
        return llm._CallTrace(
            model=model, input_digest="d",
            content=payload([{"rfc": 7, "name": "!!!", "confidence": 0.9}]),
            latency_ms=5, cost_usd=0.0,
        )

    monkeypatch.setattr(concepts, "_classify_call", fake_call)

    assert concepts.classify_batch(units) == []


def test_classify_batch_retries_once_on_bad_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    units = [ConceptInput(7, "old proposal", "old proposal")]

    attempts: list[int] = []

    def flaky(model: str, prompt: str) -> llm._CallTrace:
        attempts.append(1)
        content = (
            payload([{"rfc": 7, "name": "macros", "confidence": 0.8}])
            if len(attempts) > 1
            else "not json"
        )
        return llm._CallTrace(model=model, input_digest="d", content=content,
                              latency_ms=5, cost_usd=0.0)

    monkeypatch.setattr(concepts, "_classify_call", flaky)

    assert concepts.classify_batch(units) == [ConceptRow(7, "macros", "macros")]
    assert len(attempts) == 2


def test_classify_batch_aborts_when_the_retry_is_also_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    units = [ConceptInput(7, "old proposal", "old proposal")]

    def always_bad(model: str, prompt: str) -> llm._CallTrace:
        return llm._CallTrace(model=model, input_digest="d", content="nope",
                              latency_ms=5, cost_usd=0.0)

    monkeypatch.setattr(concepts, "_classify_call", always_bad)

    with pytest.raises(RuntimeError, match="schema-valid"):
        concepts.classify_batch(units)


def test_classify_batch_refuses_without_a_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "")

    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        concepts.classify_batch([ConceptInput(7, "t", "t")])


def test_model_slug_resolution_prefers_the_concepts_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(concepts.CONCEPTS_MODEL_SLUG_ENV, raising=False)
    monkeypatch.setenv("DECIDE_MODEL_SLUG", "org/decide-model")
    assert concepts.concepts_model_slug() == "org/decide-model"

    monkeypatch.setenv(concepts.CONCEPTS_MODEL_SLUG_ENV, "org/concepts-model")
    assert concepts.concepts_model_slug() == "org/concepts-model"


def test_derive_concepts_runs_batched_and_sorts_deterministically(
    snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[int, ...]] = []

    def classifier(batch: list[ConceptInput]) -> list[ConceptRow]:
        seen.append(tuple(unit.rfc for unit in batch))
        return [ConceptRow(unit.rfc, f"topic-{unit.rfc}", f"topic {unit.rfc}")
                for unit in batch]

    rows, pairs = concepts.derive_concepts(str(snapshot), classifier=classifier)

    assert seen == [(7, 2394)]
    assert rows == [ConceptRow(7, "topic-7", "topic 7"),
                    ConceptRow(2394, "topic-2394", "topic 2394")]
    # One RFC per concept: no pair meets the threshold, ABOUT-only is a pass.
    assert pairs == []


def test_derive_relates_thresholds_on_shared_rfcs() -> None:
    rows = [
        ConceptRow(1, "syntax", "syntax"), ConceptRow(1, "macros", "macros"),
        ConceptRow(2, "syntax", "syntax"), ConceptRow(2, "macros", "macros"),
        ConceptRow(3, "syntax", "syntax"), ConceptRow(3, "macros", "macros"),
        ConceptRow(4, "syntax", "syntax"), ConceptRow(4, "traits", "traits"),
    ]

    assert concepts.derive_relates(rows) == [
        RelateRow("macros", "syntax", 3),
    ]


def test_derive_relates_is_empty_below_threshold() -> None:
    rows = [ConceptRow(1, "a", "a"), ConceptRow(1, "b", "b"),
            ConceptRow(2, "a", "a"), ConceptRow(2, "b", "b")]

    assert concepts.derive_relates(rows) == []


def test_derive_label_concepts_maps_area_labels_without_a_key(
    snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "")

    rows, _ = concepts.derive_label_concepts(str(snapshot))

    assert rows == [
        ConceptRow(7, "syntax", "syntax"),
        ConceptRow(2394, "async-await", "async await"),
        ConceptRow(2394, "syntax", "syntax"),
    ]


def test_derive_label_concepts_caps_three_per_rfc_and_scopes_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "rfcs.jsonl").write_text(
        json.dumps({
            "rfc": 1, "title": "many labels", "status": "merged",
            "labels": ["A-a", "A-b", "A-c", "A-d", "A-e"], "content": None,
        })
        + "\n"
        + json.dumps({
            "rfc": 2, "title": "rejected labels", "status": "rejected",
            "labels": ["A-a"], "content": None,
        })
        + "\n",
        encoding="utf-8",
    )

    rows, _ = concepts.derive_label_concepts(str(tmp_path))

    assert [row.rfc for row in rows] == [1, 1, 1]
    assert [row.key for row in rows] == ["a", "b", "c"]

    monkeypatch.setenv("CONCEPTS_STATUSES", "all")
    rows_all, _ = concepts.derive_label_concepts(str(tmp_path))
    assert [row.rfc for row in rows_all] == [1, 1, 1, 2]


def test_write_artifact_emits_loader_shaped_rows(snapshot: Path) -> None:
    rows = [
        ConceptRow(2394, "syntax", "syntax"),
        ConceptRow(7, "macros", "macros"),
    ]

    path = concepts.write_artifact(rows, str(snapshot))

    lines = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0]) == {"rfc": 7, "key": "macros", "name": "macros"}
    assert json.loads(lines[1]) == {"rfc": 2394, "key": "syntax", "name": "syntax"}
    assert len(lines) == 2


def test_write_relates_is_none_when_about_only(snapshot: Path) -> None:
    assert concepts.write_relates([], str(snapshot)) is None
    assert not (snapshot / concepts.RELATES_FILE).exists()


def test_write_relates_emits_sorted_pairs(snapshot: Path) -> None:
    pairs = [RelateRow("syntax", "macros", 3), RelateRow("async-await", "syntax", 5)]

    path = concepts.write_relates(pairs, str(snapshot))

    assert path is not None
    lines = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0]) == {
        "src_key": "async-await", "dst_key": "syntax", "strength": 5,
    }
    assert len(lines) == 2
