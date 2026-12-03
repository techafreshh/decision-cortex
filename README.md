# Decision Cortex — a company brain over `rust-lang/rfcs`

**Graph Hacks (WeMakeDevs × FalkorDB) · Track 3 · Oct 15–18, 2026**

2,309 real RFC decisions, 21,623 debate comments, 2,704 classified
stances, and 1,111 topic links over 153 concepts — one graph in FalkorDB, one question box. Answers arrive
sentence-by-sentence with a citation chip on every claim that opens the exact
GitHub comment it came from; questions the corpus never answered get an honest
*no record* verdict with receipts instead of a confabulation.

**Live demo:** https://decision-cortex.techa.pro (four scripted demo buttons
first, free chat second)

**Run it (one key, $0 to replay the demo):**

```bash
cp infra/.env.example infra/.env   # set OPENROUTER_API_KEY
docker compose -f infra/docker-compose.yml up -d --build
# -> http://localhost:8080  (healthz: seeded from the committed snapshot)
```

**Read-only MCP peephole** (agents only; the web app remains the product surface):

```bash
docker compose -f infra/docker-compose.yml up -d --build
# -> MCP Streamable HTTP at http://localhost:3001 (graph `decision_cortex`)
```

| Issue concept | Upstream MCP tool |
|---|---|
| List labels / relations | `get_graph_schema` (returns `nodeLabels` + `relationshipTypes`) |
| Read-only query | `query_graph_readonly` on graph `decision_cortex` |
| Write statement (e.g. `CREATE (n:X) RETURN n`) | rejected — strict mode + `GRAPH.RO_QUERY` |

Bounded example (always carry a `LIMIT`):

```cypher
MATCH (d:Decision) RETURN d.title LIMIT 25
```

Set a ~20s client request timeout on MCP calls; the server exposes no
per-query timeout knob, so the guard is client-side. See
[`docs/mcp-notes.md`](docs/mcp-notes.md) for the rationale.

**Read next — the submission README:** [`docs/README.md`](docs/README.md)
(positioning, the graph mapped with live counts, an unedited production trace
of the graph shaping an answer, verification-set methodology, faithfulness
scoring, honest what's-real ledger)

Repo map: `snapshot/` the committed corpus · `ingest/` loader + stance/embedding
builders · `api/` the FastAPI agent core · `web/` the React SPA ·
`verification/` the pinned 40-question set · `infra/` compose + Caddy ·
`docs/` decision notes.
