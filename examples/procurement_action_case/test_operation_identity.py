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

"""Regression cases for confirmed cross-document and cross-revision receipt reuse."""
import copy
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from check_contract import check_contract
from simulator import FIX, MockConsumer, Rejected, UnknownOutcome, request_params, test_context


class OperationIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixtures = Path(self.temp.name) / 'fixtures'
        shutil.copytree(FIX, self.fixtures)
        self.consumer = MockConsumer(self.fixtures)

    def invoke(self, host='semantic', envelope=None, **kwargs):
        return self.consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), envelope or test_context(), **kwargs)

    def edit(self, filename, mutate):
        path = self.fixtures / filename
        content = yaml.safe_load(path.read_text())
        mutate(content)
        path.write_text(yaml.safe_dump(content, sort_keys=False))

    def assert_no_write_rejection(self, expected, callback):
        before = (copy.deepcopy(self.consumer.requests), self.consumer.write_count, len(self.consumer.audit))
        with self.assertRaises(Rejected) as raised:
            callback()
        self.assertEqual(raised.exception.code, expected)
        self.assertEqual((self.consumer.requests, self.consumer.write_count, len(self.consumer.audit)), before)

    def test_two_hosts_do_not_reuse_each_others_receipt(self):
        first = self.invoke('semantic')
        other_ref = self.consumer.describe_action('ontology', 'RequestOverReceiptReview')
        self.assertNotEqual(first['operation_ref']['actions_document'], other_ref['actions_document'])
        # These are distinct actions over shared business data. The second request
        # reaches the ordinary pending-request guard instead of borrowing a receipt.
        self.assert_no_write_rejection('OPEN_REVIEW_EXISTS', lambda: self.invoke('ontology'))
        self.assertEqual(self.consumer.query_outcome('buyer-demo','RequestOverReceiptReview','request-B',operation_ref=other_ref), {'status':'unknown','automatic_retry_allowed':False})
        self.assertEqual(self.consumer.query_outcome('buyer-demo','RequestOverReceiptReview','request-B',operation_ref=first['operation_ref']), first)

    def test_new_document_name_does_not_reuse_same_named_action(self):
        first = self.invoke()
        name = 'a_distinct_procurement_actions_document'
        self.edit('procurement.semantic.actions.yaml', lambda d: d.update({'name': name}))
        self.edit('procurement.semantic.binding.mock.yaml', lambda d: d['actions_ref'].update({'name': name}))
        self.assert_no_write_rejection('OPEN_REVIEW_EXISTS', self.invoke)
        self.assertEqual(self.consumer.write_count, 1)
        self.assertNotEqual(first['operation_ref']['actions_document'], self.consumer.describe_action('semantic','RequestOverReceiptReview')['actions_document'])

    def test_changed_binding_rejects_key_even_after_caller_refreshes_revision(self):
        first = self.invoke()
        self.edit('procurement.semantic.binding.mock.yaml', lambda d: d['actions'][0]['target']['mcp'].update({'server': 'https://changed-target.example.com/mcp'}))
        latest = self.consumer.describe_action('semantic','RequestOverReceiptReview')
        self.assertNotEqual(first['operation_ref']['definition_revision'], latest['definition_revision'])
        envelope = test_context(); envelope['expected_definition_revision'] = latest['definition_revision']
        self.assert_no_write_rejection('DEFINITION_REVISION_CONFLICT', lambda: self.invoke(envelope=envelope))

    def test_changed_action_contract_cannot_replay_old_success(self):
        self.invoke()
        self.edit('procurement.semantic.actions.yaml', lambda d: d['constraints'][0].update({'description': 'An explicitly revised rule contract.'}))
        self.assert_no_write_rejection('DEFINITION_REVISION_CONFLICT', self.invoke)

    def test_changed_host_contract_cannot_replay_old_success(self):
        self.invoke()
        self.edit('procurement.semantic_model.yaml', lambda d: d.update({'description': 'A revised host definition.'}))
        self.assert_no_write_rejection('DEFINITION_REVISION_CONFLICT', self.invoke)

    def test_planned_revision_mismatch_rejected_before_first_write(self):
        planned = self.consumer.describe_action('semantic','RequestOverReceiptReview')
        self.edit('procurement.semantic.binding.mock.yaml', lambda d: d['actions'][0]['target']['mcp'].update({'server': 'https://changed-target.example.com/mcp'}))
        envelope = test_context(); envelope['expected_definition_revision'] = planned['definition_revision']
        self.assert_no_write_rejection('DEFINITION_REVISION_CONFLICT', lambda: self.invoke(envelope=envelope))
        self.assertEqual(self.consumer.write_count, 0)

    def test_lost_response_lookup_keeps_original_definition_after_change(self):
        with self.assertRaises(UnknownOutcome) as lost:
            self.invoke(lose_response=True)
        original = lost.exception.operation_ref
        self.edit('procurement.semantic.binding.mock.yaml', lambda d: d['actions'][0]['target']['mcp'].update({'server': 'https://changed-target.example.com/mcp'}))
        latest = self.consumer.describe_action('semantic','RequestOverReceiptReview')
        outcome = self.consumer.query_outcome('buyer-demo','RequestOverReceiptReview','request-B',operation_ref=original)
        self.assertEqual(outcome['operation_ref'], original)
        self.assertEqual(outcome['status'], 'pending')
        self.assert_no_write_rejection('OUTCOME_DEFINITION_MISMATCH', lambda: self.consumer.query_outcome('buyer-demo','RequestOverReceiptReview','request-B',operation_ref=latest))
        self.assertEqual(self.consumer.write_count, 1)

    def test_receipt_lookup_cannot_relabel_the_action(self):
        result = self.invoke()
        self.assert_no_write_rejection('OUTCOME_DEFINITION_MISMATCH',lambda:self.consumer.query_outcome('buyer-demo','WithdrawOverReceiptReview','request-B',operation_ref=result['operation_ref']))

    def test_cached_success_still_respects_current_supplier_scope(self):
        self.invoke()
        self.assert_no_write_rejection('SUPPLIER_NOT_AUTHORIZED', lambda:self.invoke(envelope=test_context(supplier_scope=['V02'])))


    def test_binding_reference_must_resolve_to_loaded_actions_document(self):
        for host, other in (('semantic', 'ontology'), ('ontology', 'semantic')):
            filename = f'procurement.{host}.binding.mock.yaml'
            original = (self.fixtures / filename).read_text()
            for iri in (f'./procurement.{other}.actions.yaml', '../outside.actions.yaml',
                        'https://example.invalid/actions.yaml', None):
                with self.subTest(host=host, iri=iri):
                    try:
                        self.consumer = MockConsumer(self.fixtures)
                        if iri is None:
                            self.edit(filename, lambda d: d['actions_ref'].pop('iri'))
                        else:
                            self.edit(filename, lambda d: d['actions_ref'].update({'iri': iri}))
                        actions = yaml.safe_load((self.fixtures / f'procurement.{host}.actions.yaml').read_text())
                        profile = yaml.safe_load((self.fixtures / filename).read_text())
                        host_file = 'procurement.semantic_model.yaml' if host == 'semantic' else 'procurement.ontology.yaml'
                        document = yaml.safe_load((self.fixtures / host_file).read_text())
                        self.assertIn('LOCAL_BINDING_REFERENCE_UNSUPPORTED',
                                      [code for code, _ in check_contract(actions, profile, document)])
                        self.assert_no_write_rejection('HOST_REFERENCE_INVALID', lambda: self.invoke(host))
                    finally:
                        (self.fixtures / filename).write_text(original)

    def test_duplicate_selected_action_or_binding_is_not_dispatched(self):
        for host in ('semantic', 'ontology'):
            for suffix in ('actions.yaml', 'binding.mock.yaml'):
                filename = f'procurement.{host}.{suffix}'
                original = (self.fixtures / filename).read_text()
                with self.subTest(host=host, document=suffix):
                    try:
                        self.consumer = MockConsumer(self.fixtures)
                        self.edit(filename, lambda d: d['actions'].append(copy.deepcopy(d['actions'][0])))
                        self.assert_no_write_rejection('NOT_PERFORMABLE', lambda: self.invoke(host))
                    finally:
                        (self.fixtures / filename).write_text(original)

    def test_normalized_local_reference_is_accepted(self):
        for host in ('semantic', 'ontology'):
            self.consumer = MockConsumer(self.fixtures)
            filename = f'procurement.{host}.binding.mock.yaml'
            original = (self.fixtures / filename).read_text()
            with self.subTest(host=host):
                try:
                    self.edit(filename, lambda d: d['actions_ref'].update(
                        {'iri': f'././procurement.{host}.actions.yaml'}))
                    self.assertEqual(self.invoke(host)['status'], 'pending')
                    self.assertEqual(self.consumer.write_count, 1)
                finally:
                    (self.fixtures / filename).write_text(original)

    def test_wrong_binding_cannot_withdraw_pending_review(self):
        for host, other in (('semantic', 'ontology'), ('ontology', 'semantic')):
            self.consumer = MockConsumer(self.fixtures)
            first = self.invoke(host)
            filename = f'procurement.{host}.binding.mock.yaml'
            original = (self.fixtures / filename).read_text()
            with self.subTest(host=host):
                try:
                    self.edit(filename, lambda d: d['actions_ref'].update(
                        {'iri': f'./procurement.{other}.actions.yaml'}))
                    params = {'request_id' if host == 'semantic' else 'review_request':
                              first['request_id'], 'reason': 'withdraw'}
                    self.assert_no_write_rejection('HOST_REFERENCE_INVALID', lambda:
                        self.consumer.dispatch(host, 'WithdrawOverReceiptReview', params,
                                               test_context(key='withdraw-B')))
                    self.assertEqual(self.consumer.requests[first['request_id']]['status'], 'pending')
                finally:
                    (self.fixtures / filename).write_text(original)


if __name__ == '__main__':
    unittest.main(verbosity=2)
