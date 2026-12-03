"""PostgreSQL permission assertions over the live workbook shadow tables."""


async def verify_shadow_rls(test, admin, sessions, tenant):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from app.projections.drg_shadow_outbox import bind_tenant

    tables = ('drg_shadow_outbox', 'drg_shadow_audit')
    async with admin.begin() as connection:
        # Foreign-tenant sentinels are inserted after delivery stops; never publish them.
        await connection.execute(text('''INSERT INTO drg_shadow_outbox
            (tenant_id,event_id,subject,payload,status)
            SELECT 'foreign-tenant',event_id,'foreign-tenant.drg.shadow_diff',payload,'delivered'
            FROM drg_shadow_outbox WHERE tenant_id=:tenant'''), {'tenant': tenant})
        await connection.execute(text('''INSERT INTO drg_shadow_audit
            (tenant_id,event_id,envelope_hash,envelope)
            SELECT 'foreign-tenant',event_id,envelope_hash,envelope
            FROM drg_shadow_audit WHERE tenant_id=:tenant'''), {'tenant': tenant})
        for table in tables:
            test.assertEqual(await connection.scalar(text(f'SELECT count(*) FROM {table}')), 2)
            policy = (await connection.execute(text('''SELECT relrowsecurity,relforcerowsecurity
                FROM pg_class WHERE oid=to_regclass(:table)'''), {'table': table})).one()
            test.assertEqual(tuple(policy), (True, True))

    async with sessions() as session:
        async with session.begin():
            for table in tables:
                test.assertEqual(await session.scalar(text(f'SELECT count(*) FROM {table}')), 0)
        async with session.begin():
            await bind_tenant(session, tenant)
            for table in tables:
                test.assertEqual(await session.scalar(text(f'SELECT count(*) FROM {table}')), 1)
                test.assertEqual(await session.scalar(text(
                    f"SELECT count(*) FROM {table} WHERE tenant_id='foreign-tenant'")), 0)
            updated = await session.execute(text(
                "UPDATE drg_shadow_outbox SET last_error='should-not-write' WHERE tenant_id='foreign-tenant'"))
            test.assertEqual(updated.rowcount, 0)
        # Reuse the pooled session: SET LOCAL must not survive the transaction.
        async with session.begin():
            for table in tables:
                test.assertEqual(await session.scalar(text(f'SELECT count(*) FROM {table}')), 0)

    forbidden = [
        """INSERT INTO drg_shadow_outbox (tenant_id,event_id,subject,payload)
            SELECT 'foreign-tenant',event_id,subject,payload FROM drg_shadow_outbox""",
        """INSERT INTO drg_shadow_audit (tenant_id,event_id,envelope_hash,envelope)
            SELECT 'foreign-tenant',event_id,envelope_hash,envelope FROM drg_shadow_audit""",
        "UPDATE drg_shadow_outbox SET tenant_id='foreign-tenant'",
        "DELETE FROM drg_shadow_audit",
        "UPDATE drg_shadow_audit SET envelope_hash='tampered'",
    ]
    for statement in forbidden:
        async with sessions() as session:
            with test.assertRaises(DBAPIError) as caught:
                async with session.begin():
                    await bind_tenant(session, tenant)
                    await session.execute(text(statement))
            test.assertEqual(caught.exception.orig.sqlstate, '42501')
    async with admin.connect() as connection:
        for table in tables:
            test.assertEqual(await connection.scalar(text(f'SELECT count(*) FROM {table}')), 2)
        test.assertEqual(await connection.scalar(text(
            'SELECT count(*) FROM drg_shadow_outbox WHERE last_error IS NOT NULL')), 0)
