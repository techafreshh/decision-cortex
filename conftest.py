"""Pytest bootstrap: keep the native ``hnswlib`` wheel out of test processes.

``graphrag_sdk`` imports ``hnswlib`` (optionally, inside ``try``/``except
ImportError``) while its top-level package initialises, and the stock wheel
executes an illegal CPU instruction on some CI hosts — an uncatchable SIGILL
that kills the whole ``pytest`` process mid-run (seen in the offline ``ci``
job inside ``ingest/tests/test_graph.py::_stub_sdk``; the same import is
also reached by ``test_ontology``'s ``importorskip``). Nothing in this repo
exercises the SDK's ANN resolution paths (the only ``_hnswlib`` users — the
upsert/query paths used here never touch them), so pre-seeding a stub module
is behaviour-preserving for every suite: offline, integration, and live.
"""

from __future__ import annotations

import sys
import types

if "hnswlib" not in sys.modules:
    sys.modules["hnswlib"] = types.ModuleType("hnswlib")
