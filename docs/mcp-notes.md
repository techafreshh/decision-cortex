# MCP peephole notes — why the upstream server, read-only, on its own port

Rationale for the `mcp` service in `infra/docker-compose.yml` (issue #26,
PRD §16.2). Plain language, per the owner-can-explain rule.

## Why compose in the upstream server instead of a custom shim

The hand-rolled alternative was a small Python MCP shim inside `api/`
exposing `list_labels` / `list_relations` / `query_cypher` literally. It lost
because the official `falkordb/mcpserver` image already ships schema
discovery (`get_graph_schema`), a dedicated read-only query tool
(`query_graph_readonly`), and a server-side write block — a shim would
re-implement all three, add a second network surface the route-contract test
and Caddy would have to mirror, and contradict the PRD's "don't over-invest"
scope guard for this peephole.

## Why strict + default readonly together

`FALKORDB_DEFAULT_READONLY=true` only sets the default: an agent can still
write by passing `readOnly: false` to the `query_graph` tool. Adding
`FALKORDB_STRICT_READONLY=true` closes that override — strict mode rejects
any call with `readOnly: false` (or with `readOnly` left out while the
default is not true) and also rejects `delete_graph`. The pair is
load-bearing: default-only is a suggestion, strict is the guarantee. On top
of both, `query_graph_readonly` executes via `GRAPH.RO_QUERY`, so a write
statement such as `CREATE (n:X) RETURN n` fails server-side even if it ever
reaches the database.

## Why HTTP on a direct host port instead of Caddy

The peephole runs `MCP_TRANSPORT=http` with `MCP_PORT: "8080"` inside the
container, published on host port `${MCP_PORT:-3001}`. Clients speak MCP
Streamable HTTP at `http://localhost:3001`. Proxying MCP through Caddy was
rejected: it would tangle the W4 front door (`infra/Caddyfile` matchers, the
route-contract test) for no benefit, and a direct published port keeps the
web surface — the product surface — untouched. No `MCP_API_KEY` is set: the
issue says no auth.

The `stdio` (`npx -y @falkordb/mcpserver`) form stays documented upstream as
a local alternative; the compose path is the one-command run for the seeded
graph because it shares the `falkordb` host, port `6379`, and graph
`decision_cortex` with `api`/`ingest` (see `api/retrieval.py`
`connection_from_env`) instead of inventing a second naming.

## Why `latest`

The image tag is `falkordb/mcpserver:latest`, matching the upstream docs'
quickstart. A floating tag is accepted for a peephole rather than risking an
unverified pinned version that no one has exercised against the seeded
graph. If the tag ever breaks the boot, pin then — with a rehearsal.

## Why the timeout guard is client-side

The upstream server exposes no per-query timeout knob:
`executeReadOnlyQuery` forwards straight to `roQuery`. The server-side
`TIMEOUT_DEFAULT` alternative would mean entrypoint surgery on the pinned
`falkordb:6.0.2` image owned by the seed-on-boot path. So the guard is
client-side: set a ~20s request timeout on MCP calls, keep example queries
`LIMIT`-bounded (the README example carries `LIMIT 25`), and use
`includeConnections: false` / small `connectionSampleSize` on
`get_graph_schema` against very large graphs.

## What stays out

Auth/RBAC, tenants, `MCP_API_KEY` wiring, any write-capable tooling, Caddy
`/mcp` proxying, Vite entries, `web/` changes, new workflow files. The MCP
path makes zero LLM calls, so the `$10` spend doctrine is unaffected.
