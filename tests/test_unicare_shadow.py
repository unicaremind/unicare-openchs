import unittest
from jsonschema import Draft202012Validator

from unicare_shadow import build_shadow_diff


class UniCareShadowTests(unittest.TestCase):
    def test_normalizes_results_and_hashes_identities(self):
        diff = build_shadow_diff(
            tenant_id='tenant-1', encounter_id='enc-1', system='DRG',
            opendrg={'status': 'grouped', 'drg_code': 'A01', 'adrg_code': 'A1',
                     'mdc_code': 'A', 'is_valid': True},
            openchs={'status': 'grouped', 'group': 'A02', 'adrg': 'A1',
                     'mdc': 'A', 'is_valid': True},
            package_revision='drg.2026.09', artifact_hash='a' * 64,
            hash_salt='test-salt')
        self.assertEqual(diff['changed_fields'], ['group'])
        self.assertNotIn('tenant_id', diff)
        self.assertNotIn('encounter_id', diff)
        self.assertNotEqual(diff['tenant_id_hash'], 'tenant-1')
        self.assertTrue(Draft202012Validator({
            'type': 'object', 'required': ['tenant_id_hash', 'encounter_id_hash',
                                            'system', 'opendrg', 'openchs',
                                            'changed_fields', 'package_revision',
                                            'artifact_hash', 'decision']
        }).is_valid(diff))

    def test_salt_and_artifact_identity_are_required(self):
        kwargs = dict(tenant_id='t', encounter_id='e', system='DRG', opendrg=None,
                      openchs=None, package_revision='p', artifact_hash='b' * 64)
        with self.assertRaisesRegex(ValueError, 'salt'):
            build_shadow_diff(**kwargs, hash_salt='')
        with self.assertRaisesRegex(ValueError, 'artifact_hash'):
            build_shadow_diff(**{**kwargs, 'artifact_hash': 'bad'}, hash_salt='s')

    def test_dip_shadow_has_no_drg_shape(self):
        diff = build_shadow_diff(
            tenant_id='tenant-1', encounter_id='enc-1', system='DIP',
            opendrg={'status': 'ungrouped', 'group': None, 'is_valid': False},
            openchs={'status': 'grouped', 'group': 'DIP-1', 'is_valid': True},
            package_revision='dip.2026.09', artifact_hash='c' * 64,
            hash_salt='test-salt')
        self.assertEqual(diff['changed_fields'], ['status', 'group', 'is_valid'])
        self.assertNotIn('adrg', diff['openchs'])
        self.assertNotIn('mdc', diff['openchs'])

    def test_dip_rejects_drg_hierarchy_fields(self):
        kwargs = dict(tenant_id='t', encounter_id='e', system='DIP',
                      opendrg={'status': 'grouped', 'group': 'D', 'mdc': 'M'},
                      openchs=None, package_revision='p', artifact_hash='b' * 64,
                      hash_salt='s')
        with self.assertRaisesRegex(ValueError, 'DRG hierarchy'):
            build_shadow_diff(**kwargs)


if __name__ == '__main__':
    unittest.main()
