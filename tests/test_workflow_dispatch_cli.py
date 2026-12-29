"""CLI for coalesced workflow_dispatch."""

from __future__ import annotations

import json

import pytest

from value_investor.workflow_dispatch_cli import _parse_inputs_json


def test_parse_inputs_json_plain_object():
    assert _parse_inputs_json('{"max_targets": "24"}') == {"max_targets": "24"}


def test_parse_inputs_json_bash_default_extra_brace():
    """Shape from ``${INPUTS_JSON:-{}}`` when INPUTS_JSON is set (column 53 Extra data)."""
    broken = '{"max_targets": "24", "max_runtime_seconds": "4200"}}'
    assert _parse_inputs_json(broken) == {
        "max_targets": "24",
        "max_runtime_seconds": "4200",
    }


def test_parse_inputs_json_empty_default():
    assert _parse_inputs_json("") == {}
    assert _parse_inputs_json("{}") == {}


def test_parse_inputs_json_rejects_non_object():
    with pytest.raises(ValueError, match="JSON object"):
        _parse_inputs_json("[1, 2]")


def test_parse_inputs_json_rejects_unrelated_trailing_payload():
    first = {"a": "1"}
    text = json.dumps(first) + json.dumps({"b": "2"})
    with pytest.raises(ValueError, match="trailing"):
        _parse_inputs_json(text)
