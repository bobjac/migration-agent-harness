import asyncio
import os
from contextlib import nullcontext

import pytest
from sanka_harness.contracts import RunPolicy
from sanka_harness.maf_native_workflow import native_workflow, qualify_recovery
from sanka_harness.sandbox import image_id


@pytest.mark.parametrize(("results", "status", "turns"), [
    (["passed"], "COMPLETED", [0]),
    (["legacy_modules", "passed"], "COMPLETED", [0, 1]),
    (["development_route"] * 3, "LIMIT_REACHED", [0, 1, 2]),
    (["check_timeout"], "TIMEOUT", [0]),
])
def test_native_workflow_routes_verification_and_repair(results, status, turns):
    seen = []
    checks = iter(results)

    class Agent:
        async def turn(self, attempt, failure=None):
            seen.append(attempt)
            if attempt:
                assert failure == results[attempt - 1]

    result = asyncio.run(native_workflow(Agent(), lambda: next(checks),
                                         lambda *_a, **_kw: nullcontext()))
    assert result.execution_status == status
    assert seen == turns


@pytest.mark.skipif(os.environ.get("SANKA_NB21_DOCKER_TESTS") != "1", reason="requires coding image")
def test_disk_checkpoint_restores_workspace_without_replaying_work():
    source = {"manage.py": b"import sys\nassert sys.argv[1] in ('test', 'migrate')\n"}
    evidence = asyncio.run(qualify_recovery(image_id(), source, RunPolicy()))
    assert evidence["implementation_turns"] == 1
    assert evidence["checkpoint_restored"] and evidence["development_verification"] == "passed"
