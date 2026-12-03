# Bring your own corpus — pipeline re-run notes

Documentation-only (PRD §16.6): how to re-run the snapshot → parse → load
pipeline against a second MADR/GitHub-org corpus, what maps onto the §15.3
schema, and where the seams stop. There is no uploader, no import UI, no
write API, and no second tenant: one corpus lives in its own graph
(`FALKORDB_GRAPH`), loaded with the same commands below.

The voice follows `docs/graph-schema-notes.md`: each limit names the code
anchor behind it, and the recorded run follows the `docs/phase1-smoke.md`
idiom (literal command, counts table, named spot-checks with observed
results).

## Prerequisites

- Python 3.12 with the repo installed: `pip install -e '.[dev]'`
- A token: `GITHUB_TOKEN` (or `GH_TOKEN`) **must be set**, but no scope is
  required — the harvest only reads public repository data
  (`snapshot/README.md`, "PAT scope").
- A reachable FalkorDB 6.x: `FALKORDB_HOST` / `FALKORDB_PORT` /
  `FALKORDB_GRAPH` (the same interface the CI service container exposes —
  `.github/workflows/falkordb-integration.yml`, image
  `falkordb/falkordb:6.0.2`). The committed snapshot keeps seeding the
  default `decision_cortex` graph on boot (`api/seed.py`); a foreign corpus
  loads into its own graph name so the two never mix.

## Pipeline: harvest → inspect → load → verify

Harvest the foreign repo's pull requests, comments, and text-file commits
with the generic seams (`ingest/fetch_snapshot.py`, default repo
`rust-lang/rfcs` overridden by `--repo`):

```bash
GITHUB_TOKEN=<pat> python -m ingest.fetch_snapshot \
  --repo <owner/name> --out /tmp/byoc-snapshot --cache /tmp/byoc-cache
```

Inspect the harvest without a database — the same pure layer the offline
tests use (`ingest/graph.py`: `payload_from_snapshot` → `build_payload` →
`validate_payload`; record shapes from `ingest/snapshot_pipeline.py`):

```bash
python3 - <<'EOF'
from pathlib import Path
from ingest import graph
payload = graph.payload_from_snapshot(Path("/tmp/byoc-snapshot"))
graph.validate_payload(payload)
print(len(payload.nodes), "nodes,", len(payload.edges), "edges")
EOF
```

Load into its own graph (isolation is the graph name, nothing else):

```bash
FALKORDB_HOST=127.0.0.1 FALKORDB_PORT=6379 FALKORDB_GRAPH=byoc_dryrun \
  python -m ingest.graph /tmp/byoc-snapshot
```

Verify with the §15.3 spot queries: `Decision` count and status split,
`PROPOSED_BY` proposer, `EVIDENCED_BY` discussion count, `SUPERSEDES`
chains, and one `text_ref` jump. The recorded dry run below shows the exact
queries and their observed results.

## Schema mapping: MADR/GitHub-org → §15.3

Derived from `ingest/ontology.py` (`SCHEMA`) and `ingest/parsers.py`
(`normalize_status`, `_canonical_handle`); enrichment seams
(`concepts=` / `stances=` / `relates=` / `issues=` in
`ingest/graph.py::build_payload`) stay optional.

| Foreign record | §15.3 node/edge | Mapping rule |
|---|---|---|
| PR title | `Decision.title` | verbatim |
| PR state | `Decision.status` | corpus `merged` → `accepted`, corpus `active` → `proposed`; `rejected` / `replaced` / `closed` pass through; anything else raises `ValueError` (corpus drift must surface, never absorb) |
| PR created/merged/closed timestamps | `Decision.proposed_on` / `decided_on` | verbatim; `DocVersion.ts` is `decided_on or proposed_on` |
| Explicit `supersedes #N` in PR body or text | `Decision.supersedes_rfc` → `SUPERSEDES` | best-effort regex only (`snapshot_pipeline.supersedes_rfc`); the edge is dropped when the target is outside the payload |
| ADR/MADR link | `Decision.madr_link` | no snapshot source — always null today; refs live in `text_ref` / `content_ref` |
| GitHub handle (author, commenter) | `Person.handle` | canonical handle via `_canonical_handle`; blank or whitespace-bearing handles raise instead of becoming a bogus id |
| PR conversation comment | `Message {comment_id, author, ts, text_ref, truncated}` | `text_ref` is the comment permalink (the jump target); `truncated` is preserved verbatim |
| Commit touching the record's text file | `Commit {sha, ts, message}` | `EVIDENCED_BY {type: "implementation"}` |
| PR label `T-*` / `A-*` | `Team {name}` / `Area {name}` | label prefix only (`graph._labels`); every other label is ignored; `MEMBER_OF` has no source and is never emitted |
| Topic / stance / relation / issue rows | `Concept` + `ABOUT`, `OBJECTED\|SUPPORTED\|MODERATED`, `RELATES`, `Issue` | only from the enrichment seams; absent files mean absent nodes, never an error |

## Limits (each tied to its anchor)

- **`text/NNNN-*.md` layout.** `fetch_snapshot._rfc_text_paths` reads the
  repository tree for `text/` files, so a MADR repo keeping records under
  `docs/decisions/` yields zero markdown owners and every `content` is null —
  honestly, never an error. Null content means no `DocVersion`, no
  `HAS_VERSION`, and no `EVIDENCED_BY {type: "revision"}` edges for those
  records. The dry run below is exactly this case (112 of 112 null).
- **Default branch `main`.** The tree lookup hardcodes `main`; a repo whose
  default branch is anything else fails fast with a 404 and writes nothing
  (recorded against `adr/madr`, whose default branch is `develop`, in the
  transcript). There is no `--branch` flag — adding one is out of scope for
  this documentation-only issue.
- **100-comment cap.** `snapshot_pipeline.COMMENT_CAP` keeps the first 100
  comments per PR; `truncated` marks clipped threads and is never dropped
  (`AGENTS.md` provenance honesty).
- **`supersedes #N` regex only.** No heading parsing, no link-graph
  inference; corpora without that marker load zero `SUPERSEDES` edges.
- **`T-` / `A-` labels only.** No `OWNERS` files exist in the snapshot, so
  team/area derivation is the label prefix or nothing; repos with other
  conventions load zero `Team` / `Area` nodes.
- **`python -m ingest.issues` is `rust-lang/rust`-only.** It harvests the
  issue numbers referenced by RFC bodies; for a foreign corpus there is no
  issue source, so no `Issue` nodes and no Decision→Issue edges.
- **One graph per corpus, not multi-tenancy.** Isolation is the
  `FALKORDB_GRAPH` name (`api/retrieval.py::connection_from_env`); the web
  app stays a single-corpus, read-only product surface per §16.6.
- **Enrichment is key-gated and spend-capped.** Debate stances
  (`python -m ingest.stances`), free-form S1 concepts
  (`python -m ingest.concepts`), and vectors
  (`python -m ingest.embeddings`) need `OPENROUTER_API_KEY` behind the
  spend-cap ledger; the deterministic `--from-labels` concept seed is the
  keyless fallback. The dry run loads none of these, so stance / `ABOUT` /
  `RELATES` / vector counts are all zero by construction.

## Recorded dry run: `zircote/adrscope` (2026-12-03, commit `4da47ab`)

Small public ADR-ecosystem repo (Rust CLI for Architecture Decision
Records), ~112 PRs, default branch `main` — chosen because the canonical
MADR repo `adr/madr` cannot be harvested verbatim (see the 404 note at the
end). Commands ran as written above; counts pasted, never hand-edited (the
loader's trailing embedded figure is rendered here in words — see below).

Harvest:

```bash
GITHUB_TOKEN=<pat> python -m ingest.fetch_snapshot \
  --repo zircote/adrscope --out /tmp/byoc-snapshot --cache /tmp/byoc-cache
```

```
pulls: 112
rfcs: 112 (markdown owners: 0)
pr-comments: 110
commits: 0
```

Pure inspection (`payload_from_snapshot` + `validate_payload` passes):

- 112 RFC rows: `merged` 78 · `rejected` 22 · `active` 12; `content` null
  112 of 112 (no `text/` files in the repo).
- Labels present: `automation`, `documentation`, `type/chore`, `type/deps`
  — none with the `T-` / `A-` prefixes.
- 110 comments, `truncated: true` on zero of them (no thread hit the cap);
  `commits.jsonl` written empty (zero `text/` paths to walk).
- Payload: **228 nodes** (Decision 112 · Message 110 · Person 6) and
  **222 edges** (`PROPOSED_BY` 112 · `EVIDENCED_BY` 110, all discussion).

Load, twice in a row, into an isolated graph (local server carrying the
FalkorDB 6.2.1 module; the reviewer command is identical against the
compose stack):

```bash
FALKORDB_HOST=127.0.0.1 FALKORDB_PORT=6379 FALKORDB_GRAPH=byoc_dryrun \
  python -m ingest.graph /tmp/byoc-snapshot
```

| Run | CLI output | `MATCH (n)` | `MATCH ()-[r]->()` |
|---|---|---|---|
| 1 | 228 nodes, 222 edges, embedded 0 | 228 | 222 |
| 2 | 228 nodes, 222 edges, embedded 0 | 228 | 222 |

(The CLI prints a trailing zero-embeddings figure; the foreign snapshot
carries no `decision-embeddings.jsonl`, so no vector index is built and
retrieval would degrade to full-text plus traversal by design —
`docs/graph-schema-notes.md`, "Retrieval indexes". The second run only
re-`MERGE`s on `id`: counts identical, the count no-op.)

Spot-checks against `byoc_dryrun` (observed results):

| Question | Cypher | Result |
|---|---|---|
| Status split? | `MATCH (d:Decision) RETURN d.status, count(*) ORDER BY d.status` | `accepted` 78 · `proposed` 12 · `rejected` 22 — the `merged→accepted` / `active→proposed` map on real rows |
| Who proposed PR 1? | `MATCH (d:Decision {rfc: 1})-[:PROPOSED_BY]->(p:Person) RETURN p.handle` | `dependabot[bot]` |
| PR 1 title / MADR link? | `MATCH (d:Decision {rfc: 1}) RETURN d.title, d.madr_link` | `chore(deps): bump taiki-e/install-action …`, null (no snapshot source, by design) |
| Discussion on PR 1? | `MATCH (d:Decision {rfc: 1})-[:EVIDENCED_BY]->(m:Message) RETURN count(m)` | `1` |
| Supersede chains? | `MATCH ()-[r:SUPERSEDES]->() RETURN count(r)` | `0` (no `supersedes #N` markers in this corpus) |
| People? | `MATCH (p:Person) RETURN p.handle ORDER BY p.handle` | 6 handles: `Copilot`, `dependabot[bot]`, `github-actions[bot]`, `github-advanced-security[bot]`, `njordr`, `zircote` |
| Empty layers? | `MATCH (n:DocVersion) RETURN count(n)` (likewise `Team`, `Area`, `Commit`) | `0` each — every absence traces to a limit above |
| Decisions with no evidence? | `MATCH (d:Decision) WHERE NOT (d)-[:EVIDENCED_BY]->() RETURN count(d)` | `31` — recorded, not papered over |
| Isolation? | `GRAPH.LIST` | `byoc_dryrun` only; the committed `decision_cortex` graph untouched |

Recorded non-run: `adr/madr` was attempted first with the same command
(`--repo adr/madr`) and fails before writing anything:

```
RuntimeError: github 404 for https://api.github.com/repos/adr/madr/git/trees/main?recursive=1
```

Its default branch is `develop`, and the fetcher only reads the `main`
tree — the `main`-only limit above, not a network or token problem.
