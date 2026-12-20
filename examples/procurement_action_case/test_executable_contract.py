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

"""Finite evaluator must reject unsupported executable contract revisions."""
import copy
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from simulator import FIX, MockConsumer, Rejected, request_params, test_context


class ExecutableContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixtures = Path(self.temp.name) / 'fixtures'
        shutil.copytree(FIX, self.fixtures)

    def edit(self, file, change):
        path = self.fixtures / file
        original = path.read_text()
        data = yaml.safe_load(original)
        change(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        return path, original

    def assert_rejected_without_write(self, consumer, callback):
        before = copy.deepcopy((consumer.requests, consumer.outcomes, consumer.audit, consumer.write_count))
        with self.assertRaises(Rejected) as raised:
            callback()
        self.assertEqual(raised.exception.code, 'EXECUTION_CONTRACT_UNSUPPORTED')
        self.assertEqual((consumer.requests, consumer.outcomes, consumer.audit, consumer.write_count), before)

    def test_fresh_request_rejects_changed_rule_authority_and_effect(self):
        for host in ('semantic', 'ontology'):
            def change_threshold(d):
                if host == 'semantic':
                    d['constraints'][0]['expression']['sql'] = d['constraints'][0]['expression']['sql'].replace('1.05', '1.20')
                else:
                    d['constraints'][0]['expression'] = d['constraints'][0]['expression'].replace('1.05', '1.20')
            changes = {
                'threshold': change_threshold,
                'external_version': lambda d: d['constraints'][1]['external_ref'].update(version='local-demo-2'),
                'duplicate_constraint': lambda d: d['constraints'].append(copy.deepcopy(d['constraints'][0])),
                'additional_precondition': lambda d: d['actions'][0]['preconditions'].append('ReviewIsPending'),
                'changed_effect': lambda d: d['actions'][0]['affects'][0].update(operation='delete'),
            }
            for name, change in changes.items():
                with self.subTest(host=host, change=name):
                    path, original = self.edit(f'procurement.{host}.actions.yaml', change)
                    try:
                        consumer = MockConsumer(self.fixtures)
                        self.assert_rejected_without_write(consumer, lambda: consumer.dispatch(
                            host, 'RequestOverReceiptReview', request_params(host), test_context()))
                    finally:
                        path.write_text(original)

    def test_governance_threshold_changes_cannot_execute_old_rule(self):
        for host in ('semantic', 'ontology'):
            with self.subTest(host=host):
                path, original = self.edit('governance.local.yaml', lambda d:
                                           d['threshold'].update(over_receipt_ratio='1.20'))
                try:
                    consumer = MockConsumer(self.fixtures)
                    self.assert_rejected_without_write(consumer, lambda: consumer.dispatch(
                        host, 'RequestOverReceiptReview', request_params(host), test_context()))
                finally:
                    path.write_text(original)

    def test_changed_withdrawal_precondition_preserves_pending_request(self):
        for host in ('semantic', 'ontology'):
            with self.subTest(host=host):
                consumer = MockConsumer(self.fixtures)
                first = consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
                path, original = self.edit(f'procurement.{host}.actions.yaml', lambda d:
                                           d['actions'][1]['preconditions'].append('OrderLineRequiresOverReceiptReview'))
                try:
                    params = {'request_id' if host == 'semantic' else 'review_request': first['request_id'], 'reason': 'withdraw'}
                    self.assert_rejected_without_write(consumer, lambda: consumer.dispatch(
                        host, 'WithdrawOverReceiptReview', params, test_context(key='withdraw-B')))
                    self.assertEqual(consumer.requests[first['request_id']]['status'], 'pending')
                    self.assertEqual(consumer.query_outcome('buyer-demo', 'RequestOverReceiptReview',
                        'request-B', operation_ref=first['operation_ref']), first)
                finally:
                    path.write_text(original)

    def test_description_only_revision_remains_executable(self):
        for host in ('semantic', 'ontology'):
            with self.subTest(host=host):
                path, original = self.edit(f'procurement.{host}.actions.yaml', lambda d:
                                           d['constraints'][0].update(description='Clarified sample rule.'))
                try:
                    consumer = MockConsumer(self.fixtures)
                    result = consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
                    self.assertEqual(result['status'], 'pending')
                    self.assertEqual(consumer.write_count, 1)
                finally:
                    path.write_text(original)
