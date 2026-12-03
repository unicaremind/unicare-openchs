import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from dip_signing_support import signed_worker_env


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT'), 'requires explicit SDK checkout')
class DIPBusinessInputTests(unittest.TestCase):
    def setUp(self):
        sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        self.enterContext(patch.object(sys, 'path', [str(sdk), str(sdk.parents[1]), *sys.path]))
        from unicare_sdk.data.semantics.dip_business_input import (
            build_dip_case, build_dip_source_from_rows,
        )
        self.build = build_dip_case
        self.build_source = build_dip_source_from_rows
        self.kw = dict(
            encounter_id='enc-1',
            diagnoses=[{'code':'A09.0','is_primary':True,'coding_system':'ICD-10-CM','coding_version':'2026'},
                       {'code':'E11.9','is_primary':False,'coding_system':'ICD-10-CM','coding_version':'2026'}],
            procedures=[{'code':'0WQF0ZZ','is_primary':True,'coding_system':'ICD-10-PCS','coding_version':'2026'},
                        {'code':'3E0P3GC','is_primary':False,'coding_system':'ICD-10-PCS','coding_version':'2026'}],
            diagnoses_complete=True, procedures_complete=True,
            dictionary_systems={'diagnosis':'ICD-10-CM','procedure':'ICD-10-PCS'},
            dictionary_versions={'diagnosis':'2026','procedure':'2026'},
            source_revision='nhsa-batch-1', source_content_hash='a'*64)

    def test_case_preserves_explicit_rows_and_identity(self):
        case = self.build(**self.kw)
        self.assertEqual(case['principal_diagnosis'], 'A09.0')
        self.assertEqual(case['principal_procedure'], '0WQF0ZZ')
        self.assertEqual(case['secondary_diagnoses'], ['E11.9'])
        self.assertTrue(case['diagnoses_complete'])
        self.assertEqual(case['extensions']['source.content_hash'], 'a'*64)

    def test_empty_procedures_are_only_allowed_when_source_says_complete(self):
        case = self.build(**(self.kw | {'procedures': [], 'procedures_complete': True}))
        self.assertIsNone(case['principal_procedure'])
        self.assertEqual(case['secondary_procedures'], [])
        with self.assertRaises(ValueError):
            self.build(**(self.kw | {'procedures': [], 'procedures_complete': False}))

    def test_missing_or_mismatched_dictionary_and_content_identity_fail(self):
        variants = [
            {'dictionary_systems': {'diagnosis':'ICD-10-CM','procedure':'ICD-10-PCS'},
             'dictionary_versions': {'diagnosis':'2026','procedure':'2025'}},
            {'diagnoses': [{'code':'A09.0','is_primary':True,'coding_system':'ICD-11','coding_version':'2026'}]},
            {'source_content_hash': 'A'*64}, {'diagnoses_complete': 'true'},
            {'diagnoses': [], 'diagnoses_complete': False},
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                with self.assertRaises(ValueError):
                    self.build(**(self.kw | variant))

    def test_no_defaults_are_invented_for_demographics_or_procedures(self):
        case = self.build(**(self.kw | {'procedures': [], 'procedures_complete': True}))
        self.assertNotIn('age', case)
        self.assertNotIn('sex', case)
        self.assertEqual(case['secondary_procedures'], [])

    def test_producer_business_helper_uses_adapter_before_network(self):
        sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        from unicare_sdk.data.semantics.dip_test_release import CONFIG_KEYS
        from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
        config = {key:'test' for key in CONFIG_KEYS}
        config.update(DIP_OPENCHS_URL='http://127.0.0.1:8888', DIP_OPENCHS_ARTIFACT_HASH='a'*64)
        env, _, _ = signed_worker_env(folder, config)
        producer = DIPShadowSubmitter(None, env)
        event = producer.prepare_business_case(request_id=str(uuid4()), source=self.kw)
        self.assertEqual(event['schema_version'], 'v2')
        self.assertEqual(event['payload']['case']['principal_diagnosis'], 'A09.0')
        self.assertNotIn('age', event['payload']['case'])

    def test_orm_like_rows_are_normalized_only_with_explicit_metadata(self):
        source = self.build_source(
            encounter_id='enc-1',
            diagnosis_rows=[SimpleNamespace(diag_code='A09.0', is_primary=True, diag_rank=1)],
            procedure_rows=[SimpleNamespace(procedure_code='0WQF0ZZ', is_primary=True)],
            diagnoses_complete=True, procedures_complete=True,
            dictionary_systems={'diagnosis': 'ICD-10-CM', 'procedure': 'ICD-10-PCS'},
            dictionary_versions={'diagnosis': '2026', 'procedure': '2026'},
            source_revision='nhsa-batch-1', source_content_hash='a' * 64,
        )
        self.assertEqual(source['diagnoses'][0]['coding_system'], 'ICD-10-CM')
        self.assertEqual(source['procedures'][0]['code'], '0WQF0ZZ')
        with self.assertRaises(ValueError):
            self.build_source(
                encounter_id='enc-1', diagnosis_rows=[{'diag_code': 'A09.0'}],
                procedure_rows=[], diagnoses_complete=True, procedures_complete=True,
                dictionary_systems={'diagnosis': 'ICD-10-CM', 'procedure': 'ICD-10-PCS'},
                dictionary_versions={'diagnosis': '2026', 'procedure': '2026'},
                source_revision='nhsa-batch-1', source_content_hash='a' * 64,
            )
