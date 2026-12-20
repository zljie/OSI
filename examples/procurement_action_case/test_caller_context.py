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

"""Reject malformed local caller context and freeze audit inputs."""
import copy
import unittest

from simulator import MockConsumer, Rejected, request_params, test_context


class CallerContextTests(unittest.TestCase):
    def assert_rejected_unchanged(self, consumer, host, envelope, code):
        before = copy.deepcopy((consumer.requests, consumer.outcomes, consumer.audit, consumer.write_count))
        with self.assertRaises(Rejected) as raised:
            consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), envelope)
        self.assertEqual(raised.exception.code, code)
        self.assertEqual((consumer.requests, consumer.outcomes, consumer.audit, consumer.write_count), before)

    def test_role_string_is_not_a_role_collection(self):
        for host in ('semantic', 'ontology'):
            with self.subTest(host=host):
                envelope = test_context()
                envelope['roles'] = 'not_procurement_buyer'
                self.assert_rejected_unchanged(MockConsumer(), host, envelope, 'NOT_AUTHORIZED')

    def test_scope_string_is_not_a_supplier_collection(self):
        for host in ('semantic', 'ontology'):
            with self.subTest(host=host):
                envelope = test_context(supplier_scope='V010')
                self.assert_rejected_unchanged(MockConsumer(), host, envelope, 'SUPPLIER_NOT_AUTHORIZED')

    def test_cached_result_rejects_malformed_scope(self):
        for host in ('semantic', 'ontology'):
            with self.subTest(host=host):
                consumer = MockConsumer()
                result = consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
                self.assert_rejected_unchanged(consumer, host, test_context(supplier_scope='V010'), 'SUPPLIER_NOT_AUTHORIZED')
                self.assertEqual(consumer.query_outcome('buyer-demo', 'RequestOverReceiptReview',
                    'request-B', operation_ref=result['operation_ref']), result)

    def test_audit_scope_is_frozen_at_dispatch(self):
        for host in ('semantic', 'ontology'):
            with self.subTest(host=host):
                consumer = MockConsumer()
                envelope = test_context(supplier_scope=['V01'])
                result = consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), envelope)
                before = copy.deepcopy(consumer.audit)
                envelope['supplier_scope'].append('V99')
                envelope['supplier_scope'].remove('V01')
                self.assertEqual(consumer.audit, before)
                self.assertEqual(consumer.audit[0]['supplier_scope'], ['V01'])
                self.assertEqual(consumer.query_outcome('buyer-demo', 'RequestOverReceiptReview',
                    'request-B', operation_ref=result['operation_ref']), result)
                self.assertEqual(consumer.write_count, 1)
