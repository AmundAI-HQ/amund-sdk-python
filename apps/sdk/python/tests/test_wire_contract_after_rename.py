"""Tripwire: the 0.10.0 wire names the SDK sends.

0.10.0 moved every wire name to Amund (``amund.*`` resource keys, ``X-Amund-*``
headers, ``amund-python/<v>`` User-Agent, ``amund`` instrumentation scope,
``amund.*`` diagnostics fingerprints). The server keys on these strings, so a
change here needs a coordinated API release, not an SDK-only edit.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amund import client, otel_provider

_SRC = Path(__file__).resolve().parent.parent / "src" / "amund"


def _source(rel: str) -> str:
    return (_SRC / rel).read_text()


def test_otel_instrumentation_scope_name():
    assert otel_provider._INSTRUMENTATION_NAME == "amund"


def test_default_endpoint_host():
    # api.amundai.com is the only built-in host since 0.10.0.
    assert client._DEFAULT_ENDPOINT == "https://api.amundai.com/api/v1/traces/batch"


@pytest.mark.parametrize(
    ("rel", "literal"),
    [
        # Resource attributes the server reads.
        ("tracing.py", 'resource["amund.source"]'),
        ("tracing.py", 'resource["amund.framework"]'),
        ("otel_provider.py", 'resource_dict.get("amund.framework")'),
        ("otel_provider.py", 'resource_dict.get("amund.source")'),
        # HTTP headers.
        ("transport.py", '"User-Agent": f"amund-python/{__version__}"'),
        ("_internal/diagnostics.py", '"User-Agent": f"amund-python/{__version__}"'),
        ("_internal/diagnostics.py", '"X-Amund-Diagnostics"'),
        ("transport.py", '"X-Amund-Diagnostics"'),
        ("transport.py", '"X-Amund-Quota-Limit"'),
        # Default service name on log records.
        ("logging.py", '"amund-sdk-python"'),
        ("client.py", '"amund-sdk-python"'),
        # Diagnostics fingerprints the server groups on.
        ("__init__.py", 'fingerprint="amund.init"'),
        ("tracing.py", '"amund.tracing.run_exit"'),
        ("_internal/diagnostics.py", '"amund.transport.delivery"'),
        ("adapters/openai.py", 'fingerprint="amund.adapters.openai.install"'),
    ],
)
def test_wire_literal(rel, literal):
    assert literal in _source(rel), f"{literal} missing from src/amund/{rel}"
