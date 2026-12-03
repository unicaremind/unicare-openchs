"""Probe a real Temporal NHSA worker from inside its runtime image.

The worker must already be running with the checked-out NHSA workflow registered.
This probe intentionally omits DIP publication fields when the target release
registry is not configured; source Outbox is covered by check_nhsa_activity_postgres.
"""
import argparse
import asyncio
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import uuid


async def run(output: Path) -> None:
    from temporalio.client import Client, WorkflowFailureError
    from temporalio.common import WorkflowIDReusePolicy
    from domain.data_api.orchestrator.workflows.nhsa.nhsa_materialization_workflow import (
        NhsaMaterializationWorkflow,
    )

    host = __import__("os").environ.get("TEMPORAL_TARGET", "127.0.0.1:7233")
    namespace = __import__("os").environ.get("TEMPORAL_NAMESPACE", "default")
    client = await Client.connect(host, namespace=namespace)
    token = uuid.uuid4().hex[:10]
    workflow_id = f"nhsa-temporal-probe-{token}"
    tenant = __import__("os").environ.get("NHSA_TEST_TENANT", "temporal-test-tenant")
    payload = {
        "tenant_id": tenant,
        "source_batch_id": f"temporal-{token}",
        "groups": [{"source_table": "就诊信息", "rows": [{
            "mdtrt_id": f"TEMPORAL-{token}", "psn_no": f"TEMP-P-{token}",
            "medins_code": "TEMP-O", "med_type": "21",
            "begntime": "2026-01-10 08:30:00", "endtime": "2026-01-18 10:00:00",
            "ipt_days": "8", "dscg_way": "1",
        }]}],
    }
    result = await client.execute_workflow(
        NhsaMaterializationWorkflow.run, payload, id=workflow_id,
        task_queue="data-api-nhsa-materialization-queue",
        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        execution_timeout=timedelta(seconds=30),
    )
    duplicate_rejected = False
    duplicate_error = ""
    try:
        await client.execute_workflow(
            NhsaMaterializationWorkflow.run, payload, id=workflow_id,
            task_queue="data-api-nhsa-materialization-queue",
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            execution_timeout=timedelta(seconds=10),
        )
    except Exception as exc:  # Temporal's concrete error differs by SDK version.
        duplicate_rejected, duplicate_error = True, f"{type(exc).__name__}: {exc}"
    report = {
        "status": "passed" if result.get("status") == "completed" and duplicate_rejected else "failed",
        "test_only": True, "production_ready": False,
        "temporal_target": host, "namespace": namespace,
        "workflow_id": workflow_id, "request_identity": "payload source_batch_id + rows stable",
        "result": result, "duplicate_rejected": duplicate_rejected,
        "duplicate_error": duplicate_error,
        "retry_request_uuid_verified": False,
        "source_outbox_verified": False,
        "trace_metadata_stability_verified": False,
        "payload_sha256": hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if str(output) == "-":
        print(rendered, end="")
    else:
        output.write_text(rendered)
    print(json.dumps(report, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.output))


if __name__ == "__main__":
    main()
