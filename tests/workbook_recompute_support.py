"""Real recompute entrypoint against disposable PostgreSQL and Core NATS."""
import datetime as dt
import importlib.util
import json
import os
import sys
from unittest.mock import patch
from uuid import uuid4


async def verify_recompute_entry(test, sdk, schema, database_url, nc):
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    service_root = sdk.parents[1] / 'services/platform/data_api'
    with patch.object(sys, 'path', [str(service_root), str(sdk), str(sdk.parents[1]), *sys.path]):
        from app.models.nhsa_semantic_core import (
            SemanticCoreBase, ScPerson, ScEncounter, ScDiagnosis, ScSettlement, ScDrgGroup,
        )
        from app.projections.nhsa_drg_recompute import process_entity_upserted_message, EncounterLoader
    engine = create_engine(make_url(database_url).set(drivername='postgresql+psycopg2'),
                           connect_args={'options': f'-csearch_path={schema}'})
    events = None
    inputs = None
    try:
        SemanticCoreBase.metadata.create_all(engine)
        spec = importlib.util.spec_from_file_location('openchs_recompute_columns',
                    service_root/'migrations/versions/018_nhsa_drg_recompute_columns.py')
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        statements = []
        with patch.object(migration.op, 'execute', statements.append):
            migration.upgrade()
        with engine.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))
        tenant = 'synthetic-tenant'
        now = dt.datetime(2026, 9, 19)
        with Session(engine) as session:
            session.add(ScPerson(tenant_id=tenant, person_id='person', gender='male',
                                 birth_date=dt.date(1981, 9, 19)))
            session.add(ScEncounter(tenant_id=tenant, canonical_id='enc', version_id='v1',
                                   person_id='person', started_at=now, valid_time=now,
                                   transaction_time_start=now))
            session.add(ScDiagnosis(tenant_id=tenant, canonical_id='diag', version_id='v1',
                                   encounter_id='enc', diag_code='J18.900', is_primary=True,
                                   diag_rank=1, valid_time=now, transaction_time_start=now))
            for owner, suffix in [(tenant, ''), ('other-tenant', '-foreign')]:
                session.add(ScSettlement(tenant_id=owner, settlement_id='set'+suffix, encounter_id='enc'))
                session.add(ScDrgGroup(tenant_id=owner, drg_group_id='group'+suffix,
                                      settlement_id='set'+suffix, drg_code='REPORTED',
                                      adrg_code='REPORTED-A', mdc_codg='REPORTED-M'))
            session.commit()
            loaded = EncounterLoader(session).load(tenant_id=tenant, encounter_id='enc')
            test.assertTrue(loaded.ok)
            test.assertEqual(loaded.input.main_diagnosis_icd10, 'J18.900')
            test.assertEqual(loaded.input.patient_age, 45)
        events = await nc.subscribe(tenant+'.drg.recompute.*')
        inputs = await nc.subscribe(tenant+'.data.semantic_core.entity_upserted')
        await nc.flush()
        cause = str(uuid4())
        message = {'event_id': cause, 'tenant_id': tenant, 'payload': {
            'run_id': 'openchs-test', 'snapshots': [
                {'entity': 'drg_group', 'canonical_id': 'group'+suffix,
                 'fields': {'settlement_id': 'set'+suffix}} for suffix in ('', '-foreign')]}}
        await nc.publish(tenant+'.data.semantic_core.entity_upserted', json.dumps(message).encode())
        await nc.flush()
        received = await inputs.next_msg(timeout=5)
        def bind(session, tenant_id):
            session.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                            {'tenant': tenant_id})
        with patch.dict(os.environ, {'DRG_GROUPER_BACKEND': 'openchs', 'UNICARE_OPENCHS_MODE': 'research'}):
            # Defaults deliberately preserved: real factory, loader, handler and event sink.
            await process_entity_upserted_message(received, session_factory=lambda: Session(engine),
                                                  nats=nc, set_tenant=bind)
        await nc.flush()
        emitted = [json.loads((await events.next_msg(timeout=5)).data) for _ in range(2)]
        by_type = {event['event_type']: event for event in emitted}
        test.assertEqual(set(by_type), {'drg.recompute.skipped', 'drg.recompute.completed'})
        test.assertEqual(by_type['drg.recompute.skipped']['payload']['reason'], 'openchs_not_production')
        counts = by_type['drg.recompute.completed']['payload']
        for key, expected in [('computed', 0), ('skipped', 1), ('error', 0), ('mismatch', 0)]:
            test.assertEqual(counts[key], expected)
        for event in emitted:
            test.assertEqual(event['tenant_id'], tenant)
            test.assertEqual(event['causation_id'], cause)
        with engine.connect() as connection:
            rows = {row['tenant_id']: row for row in connection.execute(text(
                'SELECT * FROM semantic_core_drg_group')).mappings()}
        test.assertEqual(rows[tenant]['recompute_status'], 'skipped')
        test.assertIsNone(rows['other-tenant']['recompute_status'])
        for row in rows.values():
            test.assertEqual(row['drg_code'], 'REPORTED')
            test.assertEqual(row['adrg_code'], 'REPORTED-A')
            test.assertEqual(row['mdc_codg'], 'REPORTED-M')
            for key in ('computed_drg_code', 'computed_adrg_code', 'computed_mdc_code', 'drg_mismatch'):
                test.assertIsNone(row[key])
    finally:
        if inputs:
            await inputs.unsubscribe()
        if events:
            await events.unsubscribe()
        engine.dispose()
