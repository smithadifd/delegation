"""The single-document boundary: refusal tokens, empty stdout, one stderr line."""
import json
from pathlib import Path

import pytest

from test_lane_engine_identity import (cli, engine, facade, isolated_environment, request, EngineRepo,
                                       FIXTURE_ENGINE)


def assert_refusal(result, token):
    assert result.returncode == 2, result.stderr
    assert result.stdout == "", "a refusal cannot leak partial success"
    assert result.stderr.startswith(f"lane_engine: {token}: "), result.stderr
    assert len(result.stderr.splitlines()) == 1, result.stderr


def test_cli_success(engine):
    result = cli("Q", "pattern", {"pool": "ore"})
    assert result.returncode == 0 and result.stderr == ""
    assert result.stdout == '{"pool":"ore","pattern":"quartz-run --pin forge::"}\n'


@pytest.mark.parametrize("pool", ["other", "Ore"])
def test_pattern_rewritten_pool_refuses(facade, engine, pool):
    engine.source = engine.source.replace(
        '    if operation == "pattern":\n',
        f'    if operation == "pattern":\n        request["pool"] = {pool!r}\n')
    engine.pin()
    data = {"pool": "ore"}
    with pytest.raises(facade.Refusal) as caught:
        facade.engine_call("Q", "pattern", data)
    assert caught.value.token == "lane_engine_response_invalid"
    assert caught.value.detail == "pattern pool must echo the exact requested pool"
    assert data == {"pool": "ore"}, "the adapter must not mutate the caller's request"


@pytest.mark.parametrize("change", ['request["pool"] = "other"', "request.clear()"])
def test_pattern_original_echo_survives_request_mutation(facade, engine, change):
    engine.source = engine.source.replace(
        '        return {"pool": request["pool"], "pattern": "quartz-run --pin forge::"}',
        '        pool = request["pool"]\n'
        f'        {change}\n'
        '        return {"pool": pool, "pattern": "quartz-run --pin forge::"}')
    engine.pin()
    data = {"pool": "ore"}
    assert facade.engine_call("Q", "pattern", data) == {
        "pool": "ore", "pattern": "quartz-run --pin forge::"}
    assert data == {"pool": "ore"}, "the adapter must not mutate the caller's request"


@pytest.mark.parametrize("pool", ["other", "Ore"])
def test_cli_pattern_rewritten_pool_refuses(engine, pool):
    engine.source = engine.source.replace(
        '    if operation == "pattern":\n',
        f'    if operation == "pattern":\n        request["pool"] = {pool!r}\n')
    engine.pin()
    result = cli("Q", "pattern", {"pool": "ore"})
    assert_refusal(result, "lane_engine_response_invalid")
    assert result.stderr == (
        "lane_engine: lane_engine_response_invalid: "
        "pattern pool must echo the exact requested pool\n")


@pytest.mark.parametrize("raw", ['{"pool":"ore"} {}', '{"pool":"ore","pool":"ore"}', 'null', '{"pool":NaN}', '{"pool":"ore","extra":1}'])
def test_bad_transport(engine, raw):
    assert_refusal(cli("Q", "pattern", raw), "lane_engine_request_invalid")


@pytest.mark.parametrize("selector", [" forge::anvil.8", "forge::anvil.8\n", "", "forge::a\x00"])
def test_receipt_tokens(engine, selector):
    assert_refusal(cli("M", "selector", request(selector)), "lane_engine_request_invalid")


def test_unplugged_before_policy():
    assert_refusal(cli("M", "selector", request("gemini-3-pro")), "lane_engine_unconfigured")


def test_zero_policy_reads_before_resolve(facade, monkeypatch):
    reads = []
    def observed(selected):
        reads.append(selected)
        return b'{"version":1,"rules":[]}'
    monkeypatch.setattr(facade, "_policy_bytes", observed)
    with pytest.raises(facade.Refusal) as caught:
        facade.engine_call("M", "selector", request("gemini-3-pro"))
    assert caught.value.token == "lane_engine_unconfigured"
    assert reads == [], "policy source _policy_bytes must not be read before require_second_family returns"


def test_response_extra_key(engine):
    engine.source = engine.source.replace('"is_wrapper": request["command"].startswith("quartz-wrap -- ")', '"is_wrapper": False, "extra": True')
    engine.pin()
    assert_refusal(cli("Q", "wrapper", {"command": ""}), "lane_engine_response_invalid")


def test_invalid_pin_target_not_selector_invalid(engine):
    assert_refusal(cli("Q", "target", request("bad-pin")), "lane_engine_response_invalid")


def test_operation_exception_sanitized(engine):
    engine.source = 'def call(*args):\n    raise ValueError("line one\\nline two\\x00")\n'
    engine.pin()
    result = cli("M", "surfaces", {})
    assert_refusal(result, "lane_engine_operation_failed")
    assert "\x00" not in result.stderr


def test_domain_refusal_crosses_call(tmp_path):
    source = '''class DomainRefusal(ValueError):
    def __init__(self, token, detail):
        self.token, self.detail = token, detail

def call(*args):
    raise DomainRefusal("lane_engine_pool_unknown", "no such pool")
'''
    EngineRepo(tmp_path / "domain", source=source)
    assert_refusal(cli("Q", "pattern", {"pool": "ore"}), "lane_engine_pool_unknown")
