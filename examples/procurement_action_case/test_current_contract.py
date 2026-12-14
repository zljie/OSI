# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""Migration and target-contract regressions for this local case, not a service test."""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import yaml
from jsonschema import Draft202012Validator

import simulator
from check_contract import FIX, ROOT, check_contract, load_fixture
from simulator import MockConsumer, Rejected, request_params, test_context


class CurrentContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixtures = Path(self.temp.name) / 'fixtures'
        shutil.copytree(FIX, self.fixtures)

    def edit(self, name, mutate):
        path = self.fixtures / name
        value = yaml.safe_load(path.read_text())
        mutate(value)
        path.write_text(json.dumps(value, indent=2) + '\n' if path.suffix == '.json' else yaml.safe_dump(value, sort_keys=False))

    def assert_rejected_without_write(self, consumer, code, invoke):
        before = (copy.deepcopy(consumer.requests), consumer.write_count, len(consumer.audit))
        with self.assertRaises(Rejected) as raised:
            invoke()
        self.assertEqual(raised.exception.code, code)
        self.assertEqual((consumer.requests, consumer.write_count, len(consumer.audit)), before)

    def contracts(self):
        for host in ('semantic', 'ontology'):
            yield host, (*load_fixture(host), json.loads((FIX / 'mcp_input_schemas.json').read_text()))

    def test_concept_declarations_and_references_have_distinct_keys(self):
        action, _, host = load_fixture('ontology')
        self.assertNotIn('ontology', host)
        names = {c['name'] for c in host['concepts']}
        self.assertIn('OverReceiptReviewRequest', names)
        for concept in host['concepts']:
            self.assertNotIn('concept', concept)
            for relationship in concept.get('relationships', []):
                for role in relationship['roles']:
                    self.assertIn('concept', role)
                    self.assertNotIn('name', role)
        self.assertEqual(action['actions'][0]['parameters'][0]['concept'], 'PurchaseOrderLine')
        self.assertEqual(action['actions'][1]['affects'][0]['concept'], 'OverReceiptReviewRequest')

    def test_legacy_and_mixed_declarations_are_rejected(self):
        action, binding, host = load_fixture('ontology')
        schema = json.loads((ROOT / 'schema/ontology.json').read_text())
        for mutation in ('legacy_root', 'legacy_name', 'mixed_root'):
            changed = copy.deepcopy(host)
            if mutation == 'legacy_root':
                changed['ontology'] = changed.pop('concepts')
            elif mutation == 'legacy_name':
                changed['concepts'][0]['concept'] = changed['concepts'][0].pop('name')
            else:
                changed['ontology'] = copy.deepcopy(changed['concepts'])
            with self.subTest(mutation=mutation):
                self.assertTrue(list(Draft202012Validator(schema).iter_errors(changed)))
                self.assertIn('LOCAL_HOST_FORMAT', [c for c, _ in check_contract(action, binding, changed)])

    def test_offline_builder_reproduces_all_current_fixtures(self):
        clean = Path(self.temp.name) / 'rebuild'
        clean.mkdir()
        shutil.copytree(ROOT / 'sources', clean / 'sources')
        shutil.copy2(ROOT / 'build_fixtures.py', clean / 'build_fixtures.py')
        subprocess.run([sys.executable, str(clean / 'build_fixtures.py')], check=True, capture_output=True, text=True)
        for original in FIX.iterdir():
            if original.suffix in {'.yaml', '.json'}:
                with self.subTest(file=original.name):
                    self.assertEqual(yaml.safe_load(original.read_text()), yaml.safe_load((clean / 'fixtures' / original.name).read_text()))
        self.assertEqual(json.loads((ROOT / 'source_manifest.json').read_text()), json.loads((clean / 'source_manifest.json').read_text()))

    def test_target_rejects_unknown_mapped_wire(self):
        for host, (a, b, h, schemas) in self.contracts():
            b['actions'][0]['target']['mcp']['parameter_map']['line_id' if host == 'semantic' else 'order_line'] = 'misspelled_line_id'
            with self.subTest(host=host):
                self.assertIn('G4', [code for code, _ in check_contract(a, b, h, schemas)])

    def test_target_required_input_must_be_supplied(self):
        for host, (a, b, h, schemas) in self.contracts():
            schema = schemas['request_over_receipt_review']
            schema['properties']['approval_ticket'] = {'type': 'string'}
            schema['required'].append('approval_ticket')
            with self.subTest(host=host):
                self.assertIn('G4', [code for code, _ in check_contract(a, b, h, schemas)])

    def test_unavailable_target_schema_is_explicit_and_non_performable(self):
        for host, (a, b, h, schemas) in self.contracts():
            b['actions'][0]['target']['mcp']['tool'] = 'unresolved_tool'
            self.edit(f'procurement.{host}.binding.mock.yaml', lambda d: d['actions'][0]['target']['mcp'].update({'tool': 'unresolved_tool'}))
            consumer = MockConsumer(self.fixtures)
            with self.subTest(host=host):
                self.assertIn('LOCAL_TARGET_SCHEMA_UNAVAILABLE', [code for code, _ in check_contract(a, b, h, schemas)])
                self.assert_rejected_without_write(consumer, 'TARGET_SCHEMA_UNAVAILABLE', lambda: consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context()))

    def test_invalid_target_schema_is_not_silently_accepted(self):
        for host, (a, b, h, schemas) in self.contracts():
            schemas['request_over_receipt_review']['properties']['reason']['type'] = 'not_a_json_schema_type'
            with self.subTest(host=host):
                self.assertIn('LOCAL_TARGET_SCHEMA_INVALID', [code for code, _ in check_contract(a, b, h, schemas)])

    def test_optional_and_defaulted_parameters_are_explicitly_unsupported(self):
        for host, contract in self.contracts():
            for mode in [{'required': False}, {'default': 'B'}, {'required': False, 'default': 'B'}]:
                a, b, h, schemas = copy.deepcopy(contract)
                a['actions'][0]['parameters'][0].update(mode)
                (self.fixtures / f'procurement.{host}.actions.yaml').write_text(yaml.safe_dump(a, sort_keys=False))
                consumer = MockConsumer(self.fixtures)
                with self.subTest(host=host, mode=mode):
                    self.assertIn('LOCAL_PARAMETER_MODE_UNSUPPORTED', [code for code, _ in check_contract(a, b, h, schemas)])
                    self.assert_rejected_without_write(consumer, 'PARAMETER_MODE_UNSUPPORTED', lambda: consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context()))

    def test_references_composition_and_untyped_target_properties_are_explicitly_unsupported(self):
        for host, contract in self.contracts():
            for property_schema in [
                {'$ref': '#/$defs/reason_type'},
                {'type': 'string', 'allOf': [{'type': 'integer'}]},
                {'anyOf': [{'type': 'integer'}, {'type': 'boolean'}]},
                {'not': {'type': 'string'}},
                {},
            ]:
                a, b, h, schemas = copy.deepcopy(contract)
                target = schemas['request_over_receipt_review']
                target['$defs'] = {'reason_type': {'type': 'integer'}}
                target['properties']['reason'] = property_schema
                with self.subTest(host=host, property_schema=property_schema):
                    self.assertIn('LOCAL_TARGET_SCHEMA_UNSUPPORTED', [code for code, _ in check_contract(a, b, h, schemas)])

    def test_explicit_required_scalar_parameters_remain_supported(self):
        for host, (a, b, h, schemas) in self.contracts():
            for parameter in a['actions'][0]['parameters']:
                parameter['required'] = True
            (self.fixtures / f'procurement.{host}.actions.yaml').write_text(yaml.safe_dump(a, sort_keys=False))
            consumer = MockConsumer(self.fixtures)
            with self.subTest(host=host):
                self.assertEqual(check_contract(a, b, h, schemas), [])
                self.assertEqual(consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())['status'], 'pending')

    def test_eight_concurrent_retries_make_one_write_and_one_audit_per_host(self):
        for host in ('semantic', 'ontology'):
            consumer = MockConsumer()
            def invoke(_):
                return consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(invoke, range(8)))
            with self.subTest(host=host):
                self.assertTrue(all(result == results[0] for result in results))
                self.assertEqual((consumer.write_count, len(consumer.audit)), (1, 1))

    def test_mutating_return_value_cannot_change_saved_outcome(self):
        for host in ('semantic', 'ontology'):
            consumer = MockConsumer()
            result = consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
            original = copy.deepcopy(result)
            result['status'] = 'forged'
            result['operation_ref']['definition_revision'] = 'forged'
            with self.subTest(host=host):
                self.assertEqual(consumer.query_outcome('buyer-demo', 'RequestOverReceiptReview', 'request-B', operation_ref=original['operation_ref']), original)

    def changed_revision_case(self, change):
        for host in ('semantic', 'ontology'):
            consumer = MockConsumer(self.fixtures)
            first = consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
            change()
            with self.subTest(host=host):
                self.assert_rejected_without_write(consumer, 'DEFINITION_REVISION_CONFLICT', lambda: consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context()))
                self.assertEqual(consumer.query_outcome('buyer-demo', 'RequestOverReceiptReview', 'request-B', operation_ref=first['operation_ref']), first)

    def test_target_schema_revision_cannot_reuse_a_receipt(self):
        counter = iter(range(1, 3))
        self.changed_revision_case(lambda: self.edit('mcp_input_schemas.json', lambda d: d['request_over_receipt_review'].update({'description': f'changed target {next(counter)}'})))

    def test_governance_revision_cannot_reuse_a_receipt(self):
        counter = iter(range(1, 3))
        self.changed_revision_case(lambda: self.edit('governance.local.yaml', lambda d: d.update({'review_note': f'changed policy {next(counter)}'})))

    def test_consumer_revision_cannot_reuse_a_receipt(self):
        for host in ('semantic', 'ontology'):
            consumer = MockConsumer()
            first = consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
            with patch.object(simulator, 'CONSUMER_REVISION', 'a_changed_consumer'):
                with self.subTest(host=host):
                    self.assert_rejected_without_write(consumer, 'DEFINITION_REVISION_CONFLICT', lambda: consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context()))
                    self.assertEqual(consumer.query_outcome('buyer-demo', 'RequestOverReceiptReview', 'request-B', operation_ref=first['operation_ref']), first)

    def test_ontology_receipt_cannot_be_used_by_semantic_host(self):
        consumer = MockConsumer()
        consumer.dispatch('ontology', 'RequestOverReceiptReview', request_params('ontology'), test_context())
        other_ref = consumer.describe_action('semantic', 'RequestOverReceiptReview')
        self.assert_rejected_without_write(consumer, 'OPEN_REVIEW_EXISTS', lambda: consumer.dispatch('semantic', 'RequestOverReceiptReview', request_params('semantic'), test_context()))
        self.assertEqual(consumer.query_outcome('buyer-demo', 'RequestOverReceiptReview', 'request-B', operation_ref=other_ref), {'status': 'unknown', 'automatic_retry_allowed': False})


if __name__ == '__main__':
    unittest.main(verbosity=2)
