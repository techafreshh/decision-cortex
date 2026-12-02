"""Derive `Concept` nodes and `ABOUT`/`RELATES` edges at build time.

The Phase-1 loader provides the seam (``build_payload(concepts=...)`` reads an
optional ``snapshot/concepts.jsonl``, `docs/graph-schema-notes.md`), but the
derivation was deferred: naming an RFC's topics is model work and needs a key.
This module is that derivation, as a one-command build step:

    OPENROUTER_API_KEY=<key> python -m ingest.concepts     # writes snapshot/concepts.jsonl
    docker compose -f infra/docker-compose.yml up -d --build # seed-on-boot picks it up

Doctrine budget (AGENTS.md): extraction runs on the **cheap decision model in
batches**. RFCs are classified ``RFCS_PER_BATCH`` at a time through one
strict-JSON schema call — at most three concepts per RFC, keys slugified from
the model's names, every row carrying its grounding ``rfc``. An RFC the model
returns nothing usable for gets no row: classification never guesses a concept
to fill a file. ``RELATES`` is derived deterministically afterwards from
concept co-occurrence on the same RFCs (``strength`` = shared-RFC count, kept
only at >= ``RELATES_MIN_SHARED``), with zero extra LLM calls.

The run is spend-capped through the same ``SPEND_CAP_USD`` ledger guard as the
serving path, one ledger row per batch, so the owner sees the build's cost in
the same place as every other decision. A batch that fails after one retry
aborts the build — a partial artifact would quietly thin the topic story.

The committed artifact can also be regenerated without a key from the
maintainers' own topic tags (``python -m ingest.concepts --from-labels``):
RFC ``A-*`` labels are real corpus signal, so the label-derived seed carries
no guessed concepts either. That zero-cost deterministic path is what produced
the committed ``snapshot/concepts.jsonl`` (this sandbox has no OpenRouter
key); the S1 path above stays the enrichment route when a key is available.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from api import llm
from ingest import snapshot_pipeline
from ingest.embeddings import CONTENT_CHAR_LIMIT, decision_search_text

SNAPSHOT_DIR = "snapshot"
RFCS_FILE = "rfcs.jsonl"
OUTPUT_FILE = "concepts.jsonl"
RELATES_FILE = "relates.jsonl"

#: RFCs classified per model call. Batches of this size keep each prompt well
#: under the decision model's context while sharing the schema overhead.
RFCS_PER_BATCH = 8

#: At most this many concepts are kept per RFC, by confidence desc.
MAX_CONCEPTS_PER_RFC = 3

#: A concept pair needs this many shared RFCs before it earns a RELATES edge.
RELATES_MIN_SHARED = 3

#: Optional model-slug override for this build step only; unset, it rides the
#: serving path's S1 slug (``DECIDE_MODEL_SLUG``) — same extraction doctrine,
#: one knob when the build needs a different tradeoff than the live router.
CONCEPTS_MODEL_SLUG_ENV = "CONCEPTS_MODEL_SLUG"

_MAX_WORKERS = 4


class ConceptVerdict(BaseModel):
    """One RFC's classification: up to three free-form topic names."""

    model_config = ConfigDict(extra="forbid")

    rfc: int
    name: str
    confidence: float = Field(ge=0.0, le=1.0)


class ConceptBatch(BaseModel):
    """The strict-JSON contract for one batch of RFC classifications."""

    model_config = ConfigDict(extra="forbid")

    concepts: list[ConceptVerdict]


@dataclass(frozen=True, slots=True)
class ConceptInput:
    """One RFC classification unit with its bounded input text."""

    rfc: int
    title: str
    text: str


@dataclass(frozen=True, slots=True)
class ConceptRow:
    """One artifact row: exactly what ``build_payload(concepts=…)`` consumes."""

    rfc: int
    key: str
    name: str


@dataclass(frozen=True, slots=True)
class RelateRow:
    """One RELATES row: a co-occurring concept pair and its shared-RFC count."""

    src_key: str
    dst_key: str
    strength: int


def concepts_model_slug() -> str:
    """The build step's model slug: ``CONCEPTS_MODEL_SLUG``, else the S1 slug."""
    return (
        os.environ.get(CONCEPTS_MODEL_SLUG_ENV, "").strip()
        or llm._model_slug("DECIDE_MODEL_SLUG")
    )


def _classify_call(model: str, prompt: str) -> llm._CallTrace:
    """One strict-JSON classification call through the shared OpenRouter seam."""
    return llm._call_llm(
        model=model,
        prompt=prompt,
        response_format=_schema_response_format(),
        temperature=0.0,
    )


def load_inputs(snapshot_dir: str = SNAPSHOT_DIR) -> list[ConceptInput]:
    """Group the snapshot's RFCs into per-RFC classification units.

    By default only **merged** RFCs are classified — the decisions that shipped
    are the topic story the Impact Explorer needs, at a fraction of the corpus
    cost (set ``CONCEPTS_STATUSES=all`` to classify everything). Each unit
    carries the RFC title plus the same bounded content prefix the embeddings
    build embeds; comments stay stance evidence and are never concept-mined.
    """
    statuses = os.environ.get("CONCEPTS_STATUSES", "merged").strip().lower()
    inputs: list[ConceptInput] = []
    for record in _read_jsonl(Path(snapshot_dir) / RFCS_FILE):
        rfc = record.get("rfc")
        title = record.get("title")
        if not isinstance(rfc, int) or not isinstance(title, str):
            continue
        if statuses != "all" and record.get("status") != "merged":
            continue
        inputs.append(
            ConceptInput(rfc=rfc, title=title, text=decision_search_text(record))
        )
    return sorted(inputs, key=lambda unit: unit.rfc)


def batch_prompt(units: Sequence[ConceptInput]) -> str:
    """The batch prompt: one numbered block per RFC, names the schema echoes."""
    blocks: list[str] = []
    for index, unit in enumerate(units):
        excerpt = unit.text
        if len(excerpt) > CONTENT_CHAR_LIMIT:
            excerpt = excerpt[:CONTENT_CHAR_LIMIT] + "…"
        blocks.append(f"[{index}] rfc={unit.rfc} title={unit.title!r}\n{excerpt}")
    return (
        "You name the technical topics of RFC proposals from the rust-lang/rfcs "
        "debate corpus.\n"
        "For every numbered entry return up to three short topic names the RFC "
        "is about (for example 'async await', 'trait objects', 'macros'). "
        "Name only topics the title and excerpt support; when an entry supports "
        "no topic, return no concept for it — never guess to fill a row. "
        "Return one concept per supported topic with the same rfc value.\n\n"
        + "\n\n".join(blocks)
        + "\n"
    )


def _schema_response_format() -> dict[str, object]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "concept_batch",
            "strict": True,
            "schema": ConceptBatch.model_json_schema(),
        },
    }


def canonical_key(name: str) -> str:
    """Slugify a model-returned name into a stable concept key.

    Lowercase, non-alphanumeric runs become one ``-``, edges stripped; an
    empty result means the name carried no usable topic and is dropped.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return re.sub(r"-{2,}", "-", slug)


def classify_batch(
    units: Sequence[ConceptInput], *, decide_model: str | None = None
) -> list[ConceptRow]:
    """Classify one batch; empty/ungroundable verdicts are dropped, never guessed.

    Extraction rides the same HTTP seam, spend-cap guard, and model-slug config
    as the serving path (`api.llm`), through its private batch call — the
    locked public surface stays exactly `decide()`/`reason()`/embeddings.
    """
    if not units:
        return []
    if not os.environ.get("OPENROUTER_API_KEY", "").strip():
        raise RuntimeError(
            "OPENROUTER_API_KEY is empty; concept classification needs a key"
        )
    prompt = batch_prompt(units)
    model = decide_model or concepts_model_slug()
    try:
        trace = _classify_call(model, prompt)
        batch = ConceptBatch.model_validate_json(trace.content)
    except (llm.ModelOutputError, ValidationError):
        # One retry, then abort the build: a partial artifact would quietly
        # thin the topic story instead of failing loudly.
        trace = _classify_call(model, prompt)
        try:
            batch = ConceptBatch.model_validate_json(trace.content)
        except ValidationError as exc:
            raise RuntimeError(
                f"{model} did not return schema-valid concept JSON: {exc}"
            ) from exc
    _ledger_batch(trace)
    known = {unit.rfc for unit in units}
    by_rfc: dict[int, list[ConceptVerdict]] = {}
    for verdict in batch.concepts:
        # Empty names and RFCs outside this batch are dropped, never guessed.
        if not verdict.name.strip() or verdict.rfc not in known:
            continue
        by_rfc.setdefault(verdict.rfc, []).append(verdict)
    rows: list[ConceptRow] = []
    for rfc, verdicts in by_rfc.items():
        ordered = sorted(verdicts, key=lambda verdict: verdict.confidence, reverse=True)
        seen: set[str] = set()
        for verdict in ordered:
            key = canonical_key(verdict.name)
            if not key or key in seen:
                continue
            seen.add(key)
            rows.append(
                ConceptRow(rfc=rfc, key=key, name=verdict.name.strip().lower())
            )
            if len(seen) >= MAX_CONCEPTS_PER_RFC:
                break
    return rows


def derive_relates(rows: Sequence[ConceptRow]) -> list[RelateRow]:
    """Derive RELATES pairs from concept co-occurrence, with no LLM calls.

    A pair earns an edge when both concepts annotate at least
    ``RELATES_MIN_SHARED`` shared RFCs; ``strength`` is that shared count.
    Pairs below the threshold ship as no edge at all — ABOUT-only is a pass.
    """
    membership: dict[str, set[int]] = {}
    for row in rows:
        membership.setdefault(row.key, set()).add(row.rfc)
    keys = sorted(membership)
    pairs: list[RelateRow] = []
    for left_pos, left in enumerate(keys):
        for right in keys[left_pos + 1 :]:
            strength = len(membership[left] & membership[right])
            if strength >= RELATES_MIN_SHARED:
                pairs.append(RelateRow(src_key=left, dst_key=right, strength=strength))
    return pairs


def derive_concepts(
    snapshot_dir: str = SNAPSHOT_DIR,
    *,
    classifier: Any = classify_batch,
    limit: int | None = None,
    max_workers: int = _MAX_WORKERS,
) -> tuple[list[ConceptRow], list[RelateRow]]:
    """Classify every in-scope RFC; deterministic order, threaded batches.

    Returns ``(concept_rows, relate_rows)`` sorted by ``(rfc, key)`` and
    ``(src_key, dst_key)`` respectively, so the committed artifact is stable
    bytes for a stable corpus and classifier.
    """
    units = load_inputs(snapshot_dir)
    if limit is not None:
        units = units[:limit]
    batches = [
        units[start : start + RFCS_PER_BATCH]
        for start in range(0, len(units), RFCS_PER_BATCH)
    ]
    rows: list[ConceptRow] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for batch_rows in pool.map(lambda batch: classifier(batch), batches):
            rows.extend(batch_rows)
    rows = sorted(rows, key=lambda row: (row.rfc, row.key))
    return rows, derive_relates(rows)


def derive_label_concepts(
    snapshot_dir: str = SNAPSHOT_DIR,
) -> tuple[list[ConceptRow], list[RelateRow]]:
    """Derive concepts deterministically from the maintainers' ``A-*`` labels.

    The zero-cost, keyless seed path: an RFC's Area labels are real
    corpus-applied topic tags, so mapping them to concepts guesses nothing.
    Same scoping idiom as :func:`load_inputs` (``merged`` by default,
    ``CONCEPTS_STATUSES=all`` opt-in), same per-RFC cap, same RELATES rule —
    only the verdict source differs. RFCs with no ``A-*`` label get no row.
    """
    statuses = os.environ.get("CONCEPTS_STATUSES", "merged").strip().lower()
    membership: dict[int, list[tuple[str, str]]] = {}
    for record in _read_jsonl(Path(snapshot_dir) / RFCS_FILE):
        rfc = record.get("rfc")
        if not isinstance(rfc, int):
            continue
        if statuses != "all" and record.get("status") != "merged":
            continue
        labels = record.get("labels") or []
        tagged = sorted(
            {
                canonical_key(label[2:])
                for label in labels
                if isinstance(label, str) and label.startswith("A-")
            }
        )
        if tagged:
            membership[rfc] = [
                (key, key.replace("-", " ")) for key in tagged[:MAX_CONCEPTS_PER_RFC]
            ]
    rows = sorted(
        (
            ConceptRow(rfc=rfc, key=key, name=name)
            for rfc, tagged in membership.items()
            for key, name in tagged
        ),
        key=lambda row: (row.rfc, row.key),
    )
    return rows, derive_relates(rows)


def write_artifact(rows: Sequence[ConceptRow], out_dir: str = SNAPSHOT_DIR) -> Path:
    """Write ``concepts.jsonl`` deterministically: sorted, stable bytes."""
    path = Path(out_dir) / OUTPUT_FILE
    ordered = sorted(rows, key=lambda row: (row.rfc, row.key))
    path.write_text(
        snapshot_pipeline.render_jsonl(
            [{"rfc": row.rfc, "key": row.key, "name": row.name} for row in ordered]
        ),
        encoding="utf-8",
    )
    return path


def write_relates(pairs: Sequence[RelateRow], out_dir: str = SNAPSHOT_DIR) -> Path | None:
    """Write ``relates.jsonl`` deterministically; ``None`` when ABOUT-only."""
    if not pairs:
        return None
    path = Path(out_dir) / RELATES_FILE
    ordered = sorted(pairs, key=lambda pair: (pair.src_key, pair.dst_key))
    path.write_text(
        snapshot_pipeline.render_jsonl(
            [
                {
                    "src_key": pair.src_key,
                    "dst_key": pair.dst_key,
                    "strength": pair.strength,
                }
                for pair in ordered
            ]
        ),
        encoding="utf-8",
    )
    return path


def main() -> int:
    """The ``python -m ingest.concepts`` entrypoint; aborts on failure."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--snapshot-dir", default=SNAPSHOT_DIR)
    parser.add_argument(
        "--limit", type=int, default=None, help="classify only the first N RFCs (smoke)"
    )
    parser.add_argument(
        "--from-labels",
        action="store_true",
        help="derive from maintainer A-* labels instead of the S1 model (no key needed)",
    )
    args = parser.parse_args()
    started = time.monotonic()
    if args.from_labels:
        rows, pairs = derive_label_concepts(args.snapshot_dir)
    else:
        rows, pairs = derive_concepts(args.snapshot_dir, limit=args.limit)
    concept_path = write_artifact(rows, args.snapshot_dir)
    relates_path = write_relates(pairs, args.snapshot_dir)
    spent = llm.ledger_total_cost_usd()
    print(
        f"concepts: wrote {len(rows)} rows to {concept_path} "
        f"({len(pairs)} relates"
        f"{f' to {relates_path}' if relates_path else ', ABOUT-only'}) "
        f"in {time.monotonic() - started:.0f}s, ledger spend ${spent:.4f}"
    )
    return 0


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"snapshot file missing: {path}")
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        record = json.loads(line)
        if isinstance(record, dict):
            records.append(record)
    return records


def _ledger_batch(trace: llm._CallTrace) -> None:
    """One zero-guess ledger row per batch (digest, latency, real cost)."""
    llm.ledger_append(
        llm.LedgerRecord(
            input_digest=trace.input_digest,
            choice=len(trace.content),
            confidence=None,
            model=trace.model,
            latency_ms=trace.latency_ms,
            cost_usd=trace.cost_usd,
            escalated=False,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
