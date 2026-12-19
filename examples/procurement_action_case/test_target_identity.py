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

"""Fail-closed execution when the business object identity contract changes.

Local synthetic consumer only; no real procurement calls.
"""
import copy
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from simulator import FIX, MockConsumer, Rejected, request_params, test_context


class TargetIdentityTests(unittest.TestCase):
    def make_consumer(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fixtures = Path(temp.name) / 'fixtures'
        shutil.copytree(FIX, fixtures)
        return MockConsumer(fixtures)

    def edit(self, consumer, filename, mutate):
        path = consumer.fixture_root / filename
        data = yaml.safe_load(path.read_text())
        mutate(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False))

    def reject(self, consumer, invoke):
        before = copy.deepcopy((consumer.lines, consumer.requests, consumer.outcomes,
                                consumer.audit, consumer.write_count))
        with self.assertRaises(Rejected) as caught:
            invoke()
        self.assertEqual(caught.exception.code, 'TARGET_IDENTITY_UNSUPPORTED')
        self.assertEqual((consumer.lines, consumer.requests, consumer.outcomes,
                          consumer.audit, consumer.write_count), before)

    def change_identity(self, consumer, host, entity, key):
        filename = 'procurement.semantic_model.yaml' if host == 'semantic' else 'procurement.ontology.yaml'
        collection = 'datasets' if host == 'semantic' else 'concepts'
        key_field = 'primary_key' if host == 'semantic' else 'identify_by'
        def mutate(doc):
            next(x for x in doc[collection] if x['name'] == entity)[key_field] = key
        self.edit(consumer, filename, mutate)

    def test_composite_line_identity_rejected_before_first_write(self):
        for host, entity, key in (
            ('semantic', 'order_lines', ['line_id', 'supplier_code']),
            ('ontology', 'PurchaseOrderLine', ['id', 'supplier_code']),
        ):
            with self.subTest(host=host):
                c = self.make_consumer()
                # B is still unique in the finite sample; that is not evidence of
                # a globally unique scalar identifier under the changed model.
                self.change_identity(c, host, entity, key)
                self.reject(c, lambda: c.dispatch(host, 'RequestOverReceiptReview',
                                                  request_params(host), test_context()))

    def test_changed_single_identifier_rejected(self):
        for host, entity in (('semantic', 'order_lines'), ('ontology', 'PurchaseOrderLine')):
            with self.subTest(host=host):
                c = self.make_consumer()
                self.change_identity(c, host, entity, ['supplier_code'])
                self.reject(c, lambda: c.dispatch(host, 'RequestOverReceiptReview',
                                                  request_params(host), test_context()))

    def test_review_identity_change_rejected_on_withdrawal(self):
        for host, entity, key in (
            ('semantic', 'review_requests', ['request_id', 'line_id']),
            ('ontology', 'OverReceiptReviewRequest', ['id', 'order_line']),
        ):
            with self.subTest(host=host):
                c = self.make_consumer()
                created = c.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
                self.change_identity(c, host, entity, key)
                name = 'request_id' if host == 'semantic' else 'review_request'
                self.reject(c, lambda: c.dispatch(host, 'WithdrawOverReceiptReview',
                    {name: created['request_id'], 'reason': 'withdrawal'}, test_context(key='withdraw')))
                self.assertEqual(c.requests[created['request_id']]['status'], 'pending')

    def test_same_scalar_type_is_not_same_business_identity(self):
        for host in ('semantic', 'ontology'):
            with self.subTest(host=host):
                c = self.make_consumer()
                field, value = ('field', 'order_lines.supplier_code') if host == 'semantic' else ('concept', 'Supplier')
                self.edit(c, f'procurement.{host}.actions.yaml',
                          lambda doc: doc['actions'][0]['parameters'][0].update({field: value}))
                self.reject(c, lambda: c.dispatch(host, 'RequestOverReceiptReview',
                                                  request_params(host), test_context()))

    def test_swapped_string_wire_names_rejected(self):
        for host in ('semantic', 'ontology'):
            with self.subTest(host=host):
                c = self.make_consumer()
                identity = 'line_id' if host == 'semantic' else 'order_line'
                self.edit(c, f'procurement.{host}.binding.mock.yaml',
                    lambda d: d['actions'][0]['target']['mcp'].update(
                        {'parameter_map': {identity: 'reason', 'reason': 'purchase_order_line_id'}}))
                self.reject(c, lambda: c.dispatch(host, 'RequestOverReceiptReview',
                    {identity: 'not-the-line', 'reason': 'B'}, test_context()))

    def test_old_receipt_readback_survives_new_unsupported_key(self):
        for host, entity, key in (
            ('semantic', 'order_lines', ['line_id', 'supplier_code']),
            ('ontology', 'PurchaseOrderLine', ['id', 'supplier_code']),
        ):
            with self.subTest(host=host):
                c = self.make_consumer()
                result = c.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
                self.change_identity(c, host, entity, key)
                self.reject(c, lambda: c.dispatch(host, 'RequestOverReceiptReview',
                                                  request_params(host), test_context(key='new-key')))
                self.assertEqual(c.query_outcome('buyer-demo', 'RequestOverReceiptReview',
                    'request-B', operation_ref=result['operation_ref']), result)

    def test_singleton_alternate_key_is_sufficient_for_semantic_demo(self):
        c = self.make_consumer()
        def mutate(doc):
            dataset = next(x for x in doc['datasets'] if x['name'] == 'order_lines')
            dataset['primary_key'] = ['line_id', 'supplier_code']
            dataset['unique_keys'] = [['line_id']]
        self.edit(c, 'procurement.semantic_model.yaml', mutate)
        result = c.dispatch('semantic', 'RequestOverReceiptReview', request_params('semantic'), test_context())
        self.assertEqual(result['line_id'], 'B')
        self.assertEqual(c.write_count, 1)
