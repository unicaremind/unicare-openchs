"""Test-only fault/observation interceptor around the real registered NHSA worker.

No activity or workflow implementation is replaced. Failure scenarios shorten
only their start-to-close timeout to 8 seconds; baseline retains 10 minutes.
"""
import asyncio
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


async def run(folder):
    from sqlalchemy import event, text
    from sqlalchemy.orm import Session
    from temporalio import activity
    import temporalio.worker as tw
    from temporalio.worker import (Interceptor, ActivityInboundInterceptor,
        WorkflowInboundInterceptor, WorkflowOutboundInterceptor)
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from app.projections.nhsa_worker_session import get_engine
    import worker as registered_worker

    # A real recording provider, no remote exporter. The regular worker's
    # Temporal TracingInterceptor creates fresh activity spans on every attempt.
    trace.set_tracer_provider(TracerProvider())

    engine = get_engine()

    def readback(payload):
        with engine.connect() as c, c.begin():
            c.execute(text("SELECT set_config('app.current_tenant_id',:t,true)"), {'t': payload['tenant_id']})
            row = c.execute(text('SELECT envelope,envelope_hash,status,puback_seq FROM dip_submission_outbox '
                'WHERE event_id=CAST(:id AS UUID)'), {'id': payload['dip_request_id']}).mappings().one_or_none()
            runs = c.scalar(text('SELECT count(*) FROM nhsa_pipeline_run WHERE source_batch_id=:b'),
                            {'b': payload['source_batch_id']})
            return dict(outbox=dict(row) if row else None, pipeline_runs=runs)

    def record(payload, attempt, stage, value):
        path = folder / f"{payload['dip_request_id']}-{attempt}-{stage}.json"
        with path.open('w') as f:
            json.dump(value, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())

    class Outbound(WorkflowOutboundInterceptor):
        def start_activity(self, input):
            payload = input.args[0]
            if payload.get('source_batch_id', '').startswith(('nhsa-test-timeout-', 'nhsa-test-crash-')):
                input.start_to_close_timeout = timedelta(seconds=8)
            return super().start_activity(input)

    class Inbound(WorkflowInboundInterceptor):
        def init(self, outbound):
            super().init(Outbound(outbound))

    class ActivityObserver(ActivityInboundInterceptor):
        async def execute_activity(self, input):
            payload = input.args[0]
            if 'dip_request_id' not in payload:
                return await super().execute_activity(input)
            info = activity.info()
            attempt = info.attempt
            span = trace.get_current_span().get_span_context()
            record(payload, attempt, 'start', dict(request_id=payload['dip_request_id'],
                attempt=attempt, workflow_id=info.workflow_id, run_id=info.workflow_run_id,
                activity_id=info.activity_id, payload_hash=digest(payload),
                trace_id=f'{span.trace_id:032x}', span_id=f'{span.span_id:016x}',
                valid_trace=span.is_valid, before=readback(payload)))
            scenario = payload['source_batch_id'].split('-')[2]
            if scenario == 'timeout' and attempt == 1:
                # Real server deadline expires before business execution.
                await asyncio.sleep(60)

            def before_commit(session):
                if session.bind is not engine:
                    return
                session.flush()
                observed = readback(payload)
                current = session.execute(text('SELECT envelope,envelope_hash FROM dip_submission_outbox '
                    'WHERE event_id=CAST(:id AS UUID)'), {'id': payload['dip_request_id']}).mappings().one()
                record(payload, attempt, 'staged', dict(envelope=dict(current), independent=observed))
                if scenario == 'rollback' and attempt == 1:
                    assert observed == dict(outbox=None, pipeline_runs=0)
                    raise RuntimeError('NHSA test: fail after staging before commit')

            event.listen(Session, 'before_commit', before_commit)
            try:
                result = await super().execute_activity(input)
            except BaseException as exc:
                record(payload, attempt, 'failed', dict(error=type(exc).__name__, after=readback(payload)))
                raise
            finally:
                event.remove(Session, 'before_commit', before_commit)
            assert result['committed']
            after = readback(payload)
            record(payload, attempt, 'committed', dict(result=result, after=after))
            if scenario == 'crash' and attempt == 1:
                # The real PostgreSQL commit happened, but Temporal has not got ActivityCompleted.
                os._exit(86)
            return result

    class Faults(Interceptor):
        def intercept_activity(self, next):
            return ActivityObserver(next)

        def workflow_interceptor_class(self, input):
            return Inbound

    original = tw.Worker
    def observed_worker(*a, **kw):
        kw['interceptors'] = [*kw.get('interceptors', []), Faults()]
        return original(*a, **kw)
    tw.Worker = observed_worker
    # Standard registry, worker factory and OTEL interceptor remain active.
    await registered_worker.run_worker('nhsa_materialization')
