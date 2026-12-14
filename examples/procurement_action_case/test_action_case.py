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

"""Tests of the local demonstration and explicitly limited draft fixture checker."""
import copy
import json
import unittest

from check_contract import FIX, check_contract, load_fixture, verify_host_schemas
from simulator import MockConsumer, Rejected, UnknownOutcome, request_params, requires_review, sample_report, test_context


class HostAndContractTests(unittest.TestCase):
    def test_official_host_schema_documents(self):
        for report in verify_host_schemas():
            with self.subTest(file=report['file']):
                self.assertEqual(report['errors'], [])

    def test_draft_contract_positive_on_both_hosts(self):
        schemas = json.loads((FIX / 'mcp_input_schemas.json').read_text())
        for host in ['semantic', 'ontology']:
            with self.subTest(host=host):
                self.assertEqual(check_contract(*load_fixture(host), schemas), [])

    def test_draft_contract_negative_mutations(self):
        for host_name in ['semantic', 'ontology']:
            action, binding, host = load_fixture(host_name)
            schemas = json.loads((FIX / 'mcp_input_schemas.json').read_text())
            cases = [
                ('A1', lambda a,b,h,s: a.update({'ontology_ref' if host_name == 'semantic' else 'semantic_model_ref': {'name': 'wrong'}})),
                ('A2', lambda a,b,h,s: b['actions'][0].update({'parameters': []})),
                ('A3', lambda a,b,h,s: b['actions'][0].update({'name': 'UnknownAction'})),
                ('A4', lambda a,b,h,s: a['actions'][0]['affects'][0].update({'concept' if host_name == 'semantic' else 'dataset': 'WrongHostKey'})),
                ('B1', lambda a,b,h,s: a['actions'][0].update({'name': '9Invalid'})),
                ('B2', lambda a,b,h,s: a['actions'][0].update({'preconditions': ['MissingRule']})),
                ('B3', lambda a,b,h,s: a['actions'][0].update({'target': {}})),
                ('C1', lambda a,b,h,s: a['actions'][0]['parameters'][0].update({'field' if host_name == 'semantic' else 'concept': 'unknown.value' if host_name == 'semantic' else 'UnknownConcept'})),
                ('C5', lambda a,b,h,s: a['actions'][0]['parameters'][1].update({'required': True, 'default': 'because'})),
                ('D1', lambda a,b,h,s: a['actions'][0]['affects'][0].update({'dataset' if host_name == 'semantic' else 'concept': 'UnknownObject'})),
                ('D2', lambda a,b,h,s: a['actions'][1]['affects'][0].update({'fields' if host_name == 'semantic' else 'relationships': ['missing']})),
                ('D3', lambda a,b,h,s: a['actions'][1]['affects'][0].update({'operation': 'delete'})),
                ('D4', lambda a,b,h,s: a['actions'][0]['affects'].append(copy.deepcopy(a['actions'][0]['affects'][0]))),
                ('G1', lambda a,b,h,s: b['actions'][0]['target'].update({'http': {'endpoint': 'https://example.com', 'method': 'POST'}})),
                ('G2', lambda a,b,h,s: b['actions'][0]['target']['mcp'].update({'tool': ''})),
                ('G3', lambda a,b,h,s: b['actions'][0]['target']['mcp']['parameter_map'].update({'missing': 'wire_missing'})),
                ('G4', lambda a,b,h,s: s['request_over_receipt_review']['properties']['reason'].update({'type': 'integer'})),
                ('G8', lambda a,b,h,s: b['actions'][0]['target']['security'].update({'token': 'fake-placeholder'})),
                ('H1', lambda a,b,h,s: a['constraints'][0].pop('description')),
                ('H2', lambda a,b,h,s: a['constraints'][0].update({'datasets' if host_name == 'semantic' else 'concepts': ['Unknown']})),
                ('H3', lambda a,b,h,s: a['constraints'][0].update({'expression': {'sql': 'order_lines.no_such_field = 1'} if host_name == 'semantic' else 'PurchaseOrderLine.no_such_relationship == 1'})),
                ('H4', lambda a,b,h,s: a['constraints'][1].update({'external_ref': {'uri': ''}})),
                ('H5', lambda a,b,h,s: a['constraints'][0].update({'expression': 'wrong host form' if host_name == 'semantic' else {'sql': 'wrong host form'}})),
            ]
            for expected, mutate in cases:
                a,b,h,s = copy.deepcopy((action,binding,host,schemas))
                mutate(a,b,h,s)
                with self.subTest(host=host_name, clause=expected):
                    self.assertIn(expected, [code for code,_ in check_contract(a,b,h,s)])

    def test_entity_composite_identifier_is_not_supported(self):
        a,b,h = load_fixture('ontology')
        entity = next(c for c in h['concepts'] if c['name'] == 'PurchaseOrderLine')
        entity['identify_by'] = ['id', 'supplier_code']
        self.assertIn('C2', [code for code,_ in check_contract(a,b,h)])

    def test_projected_parameter_cannot_redeclare_datatype(self):
        a,b,h = load_fixture('semantic')
        a['actions'][0]['parameters'][0]['datatype'] = 'String'
        self.assertIn('C3', [code for code,_ in check_contract(a,b,h)])

    def test_same_type_parameters_need_distinct_descriptions(self):
        for host_name in ['semantic', 'ontology']:
            a,b,h = load_fixture(host_name)
            duplicate = copy.deepcopy(a['actions'][0]['parameters'][1])
            duplicate['name'] = 'another_reason'
            a['actions'][0]['parameters'].append(duplicate)
            self.assertIn('C4', [code for code,_ in check_contract(a,b,h)])


class RuntimeTests(unittest.TestCase):
    def invoke(self, consumer, host, line='B', context=None, **kwargs):
        return consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host, line), context or test_context(), **kwargs)

    def assert_rejected(self, code, callback, consumer):
        before = (copy.deepcopy(consumer.requests), consumer.write_count)
        with self.assertRaises(Rejected) as cm:
            callback()
        self.assertEqual(cm.exception.code, code)
        self.assertEqual((consumer.requests, consumer.write_count), before)


def runtime_case(name, host):
    def run(self):
        c = MockConsumer()
        invoke = lambda line='B', **kw: self.invoke(c, host, line, **kw)
        if name == 'success_preserves_read_facts':
            before = copy.deepcopy(c.lines)
            self.assertEqual(sample_report(c.lines), {'eligible_lines': 2, 'accepted_units': '145', 'ordered_units': '150', 'fulfillment_pct': '96.67', 'review_candidates': ['B']})
            result = invoke()
            self.assertEqual(result['status'], 'pending')
            self.assertEqual(c.lines, before)
            self.assertTrue(requires_review(c._find_line('B')))
            self.assertEqual(c.write_count, 1)
            self.assertEqual(c.audit[0]['evidence']['line_snapshot']['accepted_qty'], 55)
        elif name in ['reject_A', 'reject_C', 'reject_D', 'reject_F']:
            line = name[-1]
            self.assert_rejected('OVER_RECEIPT_RULE_FALSE', lambda: invoke(line), c)
        elif name == 'strict_boundary_next_integer':
            c._find_line('D')['accepted_qty'] = 106
            self.assertEqual(invoke('D')['status'], 'pending')
        elif name == 'selection_does_not_limit_action_month':
            self.assertEqual(invoke('E')['line_id'], 'E')
            self.assertEqual(sample_report(c.lines)['review_candidates'], ['B'])
        elif name == 'same_key_same_payload':
            self.assertEqual(invoke(), invoke())
            self.assertEqual(c.write_count, 1)
        elif name == 'same_key_changed_payload':
            invoke()
            self.assert_rejected('IDEMPOTENCY_CONFLICT', lambda: c.dispatch(host, 'RequestOverReceiptReview', request_params(host, reason='changed'), test_context()), c)
        elif name == 'different_key_open_review_exists':
            invoke()
            self.assert_rejected('OPEN_REVIEW_EXISTS', lambda: invoke(context=test_context(key='another')), c)
        elif name == 'lost_response_then_lookup':
            with self.assertRaises(UnknownOutcome) as lost:
                invoke(lose_response=True)
            self.assertEqual(c.query_outcome('buyer-demo','RequestOverReceiptReview','request-B',operation_ref=lost.exception.operation_ref)['status'], 'pending')
            self.assertEqual(c.write_count, 1)
            self.assertEqual(c.query_outcome('buyer-demo','RequestOverReceiptReview','unknown',operation_ref=lost.exception.operation_ref)['automatic_retry_allowed'], False)
        elif name == 'missing_entity':
            self.assert_rejected('TARGET_NOT_UNIQUE', lambda: invoke('missing'), c)
        elif name == 'multiple_matching_entities':
            c.lines.append(copy.deepcopy(c._find_line('B')))
            self.assert_rejected('TARGET_NOT_UNIQUE', invoke, c)
        elif name == 'stale_revision':
            c._find_line('B')['revision'] = 2
            self.assert_rejected('STALE_REVISION', invoke, c)
        elif name == 'missing_fact_fails_closed':
            c._find_line('B')['accepted_qty'] = None
            self.assert_rejected('EVALUATION_FAILED', invoke, c)
        elif name == 'evaluator_unavailable_fails_closed':
            c.rule_evaluator_available = False
            self.assert_rejected('EVALUATION_FAILED', invoke, c)
        elif name == 'unauthorized_role':
            env = test_context(); env['roles'] = []
            self.assert_rejected('NOT_AUTHORIZED', lambda: invoke(context=env), c)
        elif name == 'unauthorized_supplier':
            self.assert_rejected('SUPPLIER_NOT_AUTHORIZED', lambda: invoke(context=test_context(supplier_scope=['V02'])), c)
        elif name == 'missing_idempotency_key':
            self.assert_rejected('IDEMPOTENCY_KEY_REQUIRED', lambda: invoke(context=test_context(key='')), c)
        elif name == 'empty_reason':
            self.assert_rejected('EMPTY_REASON', lambda: c.dispatch(host,'RequestOverReceiptReview',request_params(host,reason='  '),test_context()),c)
        elif name == 'wrong_target_type':
            self.assert_rejected('TARGET_INPUT_SCHEMA', lambda: c.dispatch(host,'RequestOverReceiptReview',request_params(host,line_id=123),test_context()),c)
        elif name.startswith('withdraw_'):
            created = invoke()
            params = {'request_id' if host == 'semantic' else 'review_request': created['request_id'], 'reason': 'No longer needed.'}
            env = test_context(key='withdraw')
            if name == 'withdraw_pending_preserves_evidence':
                result = c.dispatch(host,'WithdrawOverReceiptReview',params,env)
                self.assertEqual(result['status'], 'withdrawn')
                self.assertEqual(len(c.requests), 1)
                self.assertEqual(c.write_count, 2)
                self.assertEqual(len(c.audit), 2)
                self.assertTrue(requires_review(c._find_line('B')))
            elif name == 'withdraw_nonpending_rejected':
                c.requests[created['request_id']]['status'] = 'approved'
                self.assert_rejected('REVIEW_NOT_PENDING',lambda:c.dispatch(host,'WithdrawOverReceiptReview',params,env),c)
            elif name == 'withdraw_other_actor_rejected':
                env['actor_id'] = 'another-buyer'
                self.assert_rejected('NOT_ORIGINAL_REQUESTER',lambda:c.dispatch(host,'WithdrawOverReceiptReview',params,env),c)
        else:
            self.fail(f'Unknown scenario: {name}')
    return run


RUNTIME_SCENARIOS = [
    'success_preserves_read_facts','reject_A','reject_C','reject_D','reject_F',
    'strict_boundary_next_integer','selection_does_not_limit_action_month',
    'same_key_same_payload','same_key_changed_payload','different_key_open_review_exists',
    'lost_response_then_lookup','missing_entity','multiple_matching_entities','stale_revision',
    'missing_fact_fails_closed','evaluator_unavailable_fails_closed','unauthorized_role',
    'unauthorized_supplier','missing_idempotency_key','empty_reason','wrong_target_type',
    'withdraw_pending_preserves_evidence','withdraw_nonpending_rejected','withdraw_other_actor_rejected',
]
for host_name in ['semantic','ontology']:
    for scenario in RUNTIME_SCENARIOS:
        setattr(RuntimeTests, f'test_{host_name}_{scenario}', runtime_case(scenario,host_name))


if __name__ == '__main__':
    unittest.main(verbosity=2)
