"""An independent engine with no legacy selector, surface, pool or wrapper grammar."""
import json

import pytest

from test_lane_engine_identity import (EngineRepo, cli, facade, isolated_environment, record,
                                       registry_files)


COUNTERFACTUAL = '''import re

def call(entry, operation, request):
    if operation == "surfaces":
        return {"surfaces": ["quartz"], "driving_surface": "quartz"}
    if operation == "selector":
        match = re.fullmatch(r"forge::(anvil\\.[89]|gemini-3-pro)", request["selector"])
        return {"drivable": match is not None, "provider": "forge" if match else None,
                "model": match[1] if match else None}
    if operation == "identity":
        name = request["model"].rsplit("::", 1)[-1]
        family = "mineral" if name.startswith("anvil.") else "plant" if name.startswith("fern.") else "unknown"
        return {"family": family, "provider": "forge"}
    if operation in ("catalog", "catalog_decode"):
        return {"models": [{"selector": "forge::anvil.8", "context_window": 800},
                           {"selector": "forge::anvil.9", "context_window": 900},
                           {"selector": "forge::gemini-3-pro", "context_window": None}]}
    if operation == "target":
        return {"pool": "ore"}
    if operation == "pattern":
        return {"pool": request["pool"], "pattern": "quartz-run --pin forge::"}
    if operation == "wrapper":
        return {"is_wrapper": request["command"].startswith("quartz-wrap -- ")}
    raise ValueError("unowned operation")
'''


def test_counterfactual_all_operations(tmp_path):
    EngineRepo(tmp_path / "counterfactual", source=COUNTERFACTUAL)
    def call(entry, op, request):
        result = cli(entry, op, request)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    assert call("M", "surfaces", {}) == {"surfaces": ["quartz"], "driving_surface": "quartz"}
    for pin in ["forge::anvil.8", "forge::anvil.9"]:
        req = {"surface": "quartz", "selector": pin}
        assert call("M", "selector", req) == {"drivable": True, "provider": "forge", "model": pin[7:]}
        assert call("Q", "target", req) == {"pool": "ore"}
    for pin, family in [("forge::anvil.8", "mineral"), ("gateway::anvil.9", "mineral"),
                        ("forge::fern.1", "plant"), ("forge::unknown", "unknown")]:
        assert call("M", "identity", {"model": pin})["family"] == family
    assert call("Q", "pattern", {"pool": "ore"})["pattern"] == "quartz-run --pin forge::"
    assert call("Q", "wrapper", {"command": "quartz-wrap -- quartz-run"}) == {"is_wrapper": True}
    assert call("Q", "wrapper", {"command": "bash -c quartz-wrap -- quartz-run"}) == {"is_wrapper": False}
    catalog = call("M", "catalog_decode", {"surface": "quartz", "raw": "unused by this engine"})
    assert [m["selector"] for m in catalog["models"]] == ["forge::anvil.8", "forge::anvil.9", "forge::gemini-3-pro"]
    refused = cli("M", "selector", {"surface": "quartz", "selector": "forge::gemini-3-pro"})
    assert refused.returncode == 2 and "lane_engine: gemini_pro_refused:" in refused.stderr


def test_counterfactual_registry_boundary(facade, tmp_path):
    seed, _, _ = registry_files(tmp_path)
    def load(**changes):
        seed.write_text(json.dumps({"version": 1, "gating_jobs": ["review"], "models": [record("forge::anvil.8", **changes)]}))
        return facade.load_registry(None, defaults_path=seed, job_ids=["review"])

    with pytest.raises(ValueError, match="contradicts its id"):
        load(provider="forge")
    # The registry checks the shape of a surface token only; whether the engine
    # drives that surface is checked where the surface is used.
    line = {"provider": "anthropic", "line": "anvil", "iteration": [8]}
    assert load(surfaces=["quartz"], **line).registry.records_by_id["forge::anvil.8"].surfaces == ("quartz",)
    with pytest.raises(ValueError, match="not a surface"):
        load(surfaces=["Bad Token"], **line)
