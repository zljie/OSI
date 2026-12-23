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

"""Regression for action compensation identity: two review events on the same line.

This is a local simulator test, not evidence of real service execution.
"""
import unittest
from simulator import MockConsumer, Rejected, request_params, test_context, sample_report


class ReviewEventIdentityTests(unittest.TestCase):
    def test_same_line_new_review_is_not_the_old_withdrawal_target(self):
        for host in ("semantic", "ontology"):
            with self.subTest(host=host):
                c = MockConsumer()
                before = sample_report(c.lines)
                first = c.dispatch(host, "RequestOverReceiptReview", request_params(host), test_context(key="event-1"))
                key = "request_id" if host == "semantic" else "review_request"
                params = {key: first["request_id"], "reason": "Withdraw the first event"}
                ctx = test_context(key="withdraw-event-1")
                withdrawn = c.dispatch(host, "WithdrawOverReceiptReview", params, ctx)
                second = c.dispatch(host, "RequestOverReceiptReview", request_params(host), test_context(key="event-2"))
                self.assertEqual(first["line_id"], second["line_id"])
                self.assertNotEqual(first["request_id"], second["request_id"])
                self.assertEqual(c.dispatch(host, "WithdrawOverReceiptReview", params, ctx), withdrawn)
                with self.assertRaises(Rejected) as exc:
                    c.dispatch(host, "WithdrawOverReceiptReview", params,
                               test_context(key="fresh-withdraw-old", revision=withdrawn["revision"]))
                self.assertEqual(exc.exception.code, "REVIEW_NOT_PENDING")
                self.assertEqual(c.requests[second["request_id"]]["status"], "pending")
                self.assertEqual(c.write_count, 3)
                self.assertEqual(len(c.audit), 3)
                self.assertEqual(c.query_outcome("buyer-demo", "WithdrawOverReceiptReview",
                                 "withdraw-event-1", operation_ref=withdrawn["operation_ref"]), withdrawn)
                self.assertEqual(sample_report(c.lines), before)
