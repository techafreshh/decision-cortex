"""Contract for the read-only MCP peephole (issue #26, PRD §16.2).

Mirrors the ``test_route_contract`` idiom: read the compose file and README as
plain text, assert substrings with no services running. The peephole composes
in the upstream ``falkordb/mcpserver`` image, so the contract binds its flags
(strict-readonly pair, HTTP transport, published port, no auth) and the
documented one-command run.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE = _ROOT / "infra" / "docker-compose.yml"
_ENV_EXAMPLE = _ROOT / "infra" / ".env.example"
_README = _ROOT / "README.md"


def _read(path: Path) -> str:
    assert path.exists(), f"expected file missing: {path}"
    return path.read_text(encoding="utf-8")


def test_mcp_service_uses_upstream_image() -> None:
    source = _read(_COMPOSE)
    assert "mcp:" in source
    assert "falkordb/mcpserver" in source


def test_mcp_service_is_strict_readonly() -> None:
    source = _read(_COMPOSE)
    assert "FALKORDB_DEFAULT_READONLY" in source
    assert "FALKORDB_STRICT_READONLY" in source
    # Both flags must be true together: default-only is per-call overridable.
    compact = source.replace(" ", "").replace('"', "").replace("'", "")
    assert "FALKORDB_DEFAULT_READONLY:true" in compact
    assert "FALKORDB_STRICT_READONLY:true" in compact


def test_mcp_service_uses_http_transport_with_published_port() -> None:
    source = _read(_COMPOSE)
    compact = source.replace(" ", "").replace('"', "").replace("'", "")
    assert "MCP_TRANSPORT:http" in compact
    assert "${MCP_PORT:-3001}" in source
    assert "FALKORDB_HOST:falkordb" in compact


def test_mcp_service_has_no_auth_and_waits_for_falkordb() -> None:
    source = _read(_COMPOSE)
    assert "MCP_API_KEY" not in source
    assert "service_healthy" in source


def test_env_example_documents_mcp_port() -> None:
    assert "MCP_PORT" in _read(_ENV_EXAMPLE)


def test_readme_documents_peephole_run_and_tools() -> None:
    source = _read(_README)
    assert "decision_cortex" in source
    assert "get_graph_schema" in source
    assert "query_graph_readonly" in source
    assert "docker compose -f infra/docker-compose.yml up -d --build" in source
    assert "http://localhost:3001" in source


def test_readme_documents_write_rejection_and_bounded_query() -> None:
    source = _read(_README)
    lowered = source.lower()
    assert "reject" in lowered
    assert "LIMIT" in source
