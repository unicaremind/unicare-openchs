"""Run the real NHSA activity on an owned disposable PostgreSQL deployment.

Uses synthetic Bronze/source inputs and ORM-created NHSA tables, not production
migration or Policy approval evidence. Temporal scheduling is a separate check.
"""
import argparse
import asyncio
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from run_dip_worker_rehearsal import save


async def exercise(args, state):
    from sqlalchemy import create_engine, event, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session

    env = json.loads((args.output/'A/worker-env.json').read_text())
    url = make_url(env['DIP_SHADOW_OUTBOX_DATABASE_URL']).set(drivername='postgresql+psycopg2')
    if (url.host != '127.0.0.1' or url.port != state['pg_port']
            or url.username != state['role'] or url.database != 'postgres'):
        raise ValueError('Database URL does not match the owned rehearsal deployment')
    save(args.output/'nhsa-activity-check.json', dict(status='running', test_only=True,
                                                   production_ready=False))
    os.environ.update(env)
    os.environ.update(DATA_API_DATABASE_URL=url.render_as_string(hide_password=False),
                      DIP_NHSA_SUBMISSION_ENABLED='true', UNICARE_NHSA_WRITE_POLICY='off',
                      UNICARE_PROFILE='test', PYTHONDONTWRITEBYTECODE='1')
    from app.models.nhsa_semantic_core import SemanticCoreBase
    from app.models.nhsa_governance import NhsaGovernanceBase
    from app.projections.nhsa_worker_session import get_engine
    from domain.data_api.orchestrator.workflows.nhsa.nhsa_materialization_workflow import materialize_nhsa_batch

    tenant, role = state['tenant'], state['role']
    if not re.fullmatch(r'dip_app_[0-9a-f]{12}', role):
        raise ValueError('Unexpected rehearsal role')
    admin = create_engine(url.set(username='postgres', password=None), hide_parameters=True)
    engine = get_engine()
    tables = list(SemanticCoreBase.metadata.sorted_tables) + list(NhsaGovernanceBase.metadata.sorted_tables)
    try:
        # Actual ORM models on PostgreSQL. Deliberately not claimed as migration acceptance.
        SemanticCoreBase.metadata.create_all(admin)
        NhsaGovernanceBase.metadata.create_all(admin)
        with admin.begin() as conn:
            for table in tables:
                name = conn.dialect.identifier_preparer.quote(table.name)
                conn.execute(text(f'GRANT SELECT, INSERT, UPDATE ON {name} TO {role}'))
                if 'tenant_id' in table.c:
                    conn.execute(text(f'ALTER TABLE {name} ENABLE ROW LEVEL SECURITY'))
                    conn.execute(text(f'ALTER TABLE {name} FORCE ROW LEVEL SECURITY'))
                    exists = conn.scalar(text('SELECT count(*) FROM pg_policies WHERE '
                        "schemaname='public' AND tablename=:t AND policyname='nhsa_activity_test_tenant'"),
                        {'t': table.name})
                    if not exists:
                        conn.execute(text(f'CREATE POLICY nhsa_activity_test_tenant ON {name} '
                            "USING (tenant_id=current_setting('app.current_tenant_id',true)) "
                            "WITH CHECK (tenant_id=current_setting('app.current_tenant_id',true))"))

        def snapshot():
            with engine.connect() as conn, conn.begin():
                conn.execute(text("SELECT set_config('app.current_tenant_id',:t,true)"), {'t': tenant})
                return {t.name: conn.scalar(text(f'SELECT count(*) FROM "{t.name}"'))
                        for t in tables if 'tenant_id' in t.c} | {
                    'dip_submission_outbox': conn.scalar(text('SELECT count(*) FROM dip_submission_outbox'))}

        def business_digest():
            with engine.connect() as conn, conn.begin():
                conn.execute(text("SELECT set_config('app.current_tenant_id',:t,true)"), {'t': tenant})
                rows = {t.name: sorted(conn.scalars(text(
                    f'SELECT row_to_json(r)::text FROM "{t.name}" r')).all())
                    for t in tables if 'tenant_id' in t.c}
                return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()

        with engine.connect() as conn:
            assert tuple(conn.execute(text('SELECT rolsuper,rolbypassrls FROM pg_roles '
                'WHERE rolname=current_user')).one()) == (False, False)
        token = uuid4().hex[:12]
        source = dict(encounter_id='SYNTHETIC-NHSA-'+token,
            diagnoses=[dict(code='A09.0', is_primary=True, coding_system='ICD-10-CM', coding_version='2026')],
            procedures=[], diagnoses_complete=True, procedures_complete=True,
            dictionary_systems={'diagnosis': 'ICD-10-CM', 'procedure': 'ICD-10-PCS'},
            dictionary_versions={'diagnosis': '2026', 'procedure': '2026'},
            source_revision='synthetic-'+token, source_content_hash=hashlib.sha256(token.encode()).hexdigest())
        payload = dict(tenant_id=tenant, source_batch_id='activity-'+token,
            groups=[dict(source_table='就诊信息', rows=[dict(
                mdtrt_id=source['encounter_id'], psn_no='SYNTHETIC-PERSON-'+token,
                medins_code='SYNTHETIC-ORG', med_type='21', begntime='2026-01-10 08:30:00',
                endtime='2026-01-18 10:00:00', ipt_days='8', dscg_way='1')])],
            dip_source=source, dip_request_id=str(uuid4()))

        baseline = snapshot()
        observations = []
        transaction_ids = []
        fail = True

        class InjectedFailure(RuntimeError):
            pass

        def before_commit(session):
            if session.bind is not engine:
                return
            session.flush()
            # Both writes have happened in this transaction, but another connection sees neither.
            count = session.scalar(text('SELECT count(*) FROM dip_submission_outbox WHERE event_id=CAST(:id AS UUID)'),
                                   {'id': payload['dip_request_id']})
            assert count == 1
            xid = session.scalar(text('SELECT pg_current_xact_id()::text'))
            assert session.scalar(text('SELECT xmin::text FROM dip_submission_outbox '
                'WHERE event_id=CAST(:id AS UUID)'), {'id': payload['dip_request_id']}) == xid
            for table in ('semantic_core_person', 'semantic_core_encounter',
                          'nhsa_pipeline_run', 'nhsa_source_record_link'):
                assert session.scalar(text(f'SELECT count(*) FROM {table} WHERE xmin::text=:x'),
                                      {'x': xid}) > 0
            transaction_ids.append(xid)
            assert snapshot() == baseline
            observations.append(True)
            if fail:
                raise InjectedFailure('after business and outbox writes, before commit')

        event.listen(Session, 'before_commit', before_commit)
        try:
            try:
                await materialize_nhsa_batch(deepcopy(payload))
            except InjectedFailure:
                pass
            else:
                raise AssertionError('Fault did not reach actual activity transaction')
            assert observations == [True] and snapshot() == baseline
            fail = False
            result = await materialize_nhsa_batch(deepcopy(payload))
        finally:
            event.remove(Session, 'before_commit', before_commit)
        assert result['committed'] and result['status'] == 'completed' and result['upserted'] >= 2
        committed = snapshot()
        assert committed['dip_submission_outbox'] == baseline['dip_submission_outbox'] + 1
        for table, delta in (('semantic_core_person', 1), ('semantic_core_encounter', 1),
                             ('nhsa_pipeline_run', 1), ('nhsa_source_record_link', 2)):
            assert committed[table] == baseline[table] + delta
        assert observations == [True, True]

        def receipt():
            with engine.connect() as conn, conn.begin():
                conn.execute(text("SELECT set_config('app.current_tenant_id',:t,true)"), {'t': tenant})
                return tuple(conn.execute(text('SELECT envelope,envelope_hash,status,attempts '
                    'FROM dip_submission_outbox WHERE event_id=CAST(:id AS UUID)'),
                    {'id': payload['dip_request_id']}).one())

        first = receipt()
        retry_payload = deepcopy(payload)
        retry_payload.update(correlation_id='changed-trace-correlation',
                             metadata={'traceparent': 'synthetic-second-attempt'})
        replay = await materialize_nhsa_batch(retry_payload)
        assert replay['committed'] and receipt() == first
        replay_counts = snapshot()
        assert replay_counts['dip_submission_outbox'] == committed['dip_submission_outbox']
        for table in ('semantic_core_person', 'semantic_core_encounter', 'nhsa_source_record_link'):
            assert replay_counts[table] == committed[table]
        assert replay_counts['nhsa_pipeline_run'] == committed['nhsa_pipeline_run'] + 1
        before_conflict = business_digest()
        conflict = deepcopy(payload)
        conflict['dip_source']['source_revision'] += '-conflict'
        conflict['groups'][0]['rows'][0]['ipt_days'] = '99'
        try:
            await materialize_nhsa_batch(conflict)
        except ValueError as exc:
            assert 'conflict' in str(exc).lower()
        else:
            raise AssertionError('Conflicting source revision accepted')
        assert snapshot() == replay_counts and receipt() == first
        assert business_digest() == before_conflict
        report = dict(status='passed', test_only=True, production_ready=False, actual_activity=True,
            actual_transformer_runner_materializer=True, synthetic_inputs=True,
            schema_setup='ORM metadata plus test RLS; not production migrations',
            policy_mode='off', temporal_verified=False, non_superuser=True,
            invisible_before_commit=True, failure_after_staging_rolls_back=True,
            business_and_outbox_same_xid=True, transaction_ids=transaction_ids,
            retry_after_rollback_commits=True, committed_retry_preserves_outbox=True,
            activity_outer_trace_change_preserves_outbox=True,
            source_conflict_rolls_back=True, request_id=payload['dip_request_id'],
            result=result, counts_before=baseline, counts_committed=committed,
            counts_after_replay=replay_counts,
            source_hashes={str(p.relative_to(args.unicare)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [args.unicare/relative for relative in (
                    'domain/data_api/orchestrator/workflows/nhsa/nhsa_materialization_workflow.py',
                    'services/platform/data_api/app/projections/nhsa_materialization_runner.py',
                    'services/platform/data_api/app/projections/nhsa_canonical_materializer.py',
                    'shared/sdk/unicare_sdk/data/semantics/dip_submission_outbox.py')]},
            harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        save(args.output/'nhsa-activity-check.json', report)
        print(json.dumps(report))
    finally:
        engine.dispose()
        admin.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--unicare', required=True, type=Path)
    parser.add_argument('--runtime', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.output, args.unicare = args.output.resolve(), args.unicare.resolve()
    state = json.loads((args.output/'deployment.json').read_text())
    if state.get('test_only') is not True or state.get('stopped') or state.get('submission_relays'):
        raise ValueError('Requires owned test deployment without external source relays')
    if args.runtime:
        asyncio.run(exercise(args, state))
        return
    from check_dip_worker_rehearsal import owned_containers
    owned = owned_containers(args.output, state)
    if not any(c['Name'].lstrip('/') == state['containers'][0] and c['State']['Running'] for c in owned):
        raise ValueError('Owned PostgreSQL is not running')
    root = Path(__file__).resolve().parents[1]
    cmd = ['docker', 'run', '--rm', '--network', 'host', '--read-only', '--tmpfs', '/tmp',
           '--user', f'{os.getuid()}:{os.getgid()}',
           '--label', 'openchs.test_rehearsal='+str(args.output),
           '--entrypoint', 'python', '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e',
           'PYTHONPATH='+':'.join(map(str, [root/'scripts', args.unicare/'services/platform/data_api',
                                           args.unicare/'shared/sdk', args.unicare]))]
    for path in [root/'scripts', root/'schemas', *[args.unicare/p for p in
                 ('shared', 'unicare_kernel', 'kernel', 'domain', 'services/platform/data_api')]]:
        cmd += ['-v', f'{path}:{path}:ro']
    cmd += ['-v', f'{args.output}:{args.output}', state['image_id'], str(Path(__file__).resolve()),
            '--runtime', '--output', str(args.output), '--unicare', str(args.unicare)]
    subprocess.run(cmd, check=True, timeout=120)


if __name__ == '__main__':
    main()
