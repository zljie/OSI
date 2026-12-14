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

"""Build reviewable fixtures; no service calls and no repository mutations."""
from pathlib import Path
import json
import yaml

ROOT = Path(__file__).resolve().parent
FIX = ROOT / 'fixtures'
FIX.mkdir(exist_ok=True)
LICENSE_HEADER = (ROOT / 'sources/procurement_fulfillment.semantic_model.yaml').read_text().split('\n\n', 1)[0] + '\n\n'

def write_yaml(name, data):
    (FIX / name).write_text(LICENSE_HEADER + '# Discussion fixture; Action contract follows proposal #871, not a formal Actions standard.\n' + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding='utf-8')

model = yaml.safe_load((ROOT / 'sources/procurement_fulfillment.semantic_model.yaml').read_text())
model['description'] += ' Local review-request extension for the Actions discussion.'
model['datasets'].append({
    'name': 'review_requests', 'source': 'procurement.review_requests',
    'description': 'One row per review request. The service assigns request_id; status is pending or withdrawn in this demonstration.',
    'primary_key': ['request_id'],
    'fields': [{'name': n, 'datatype': 'String', 'expression': {'sql': n}} for n in ['request_id', 'line_id', 'reason', 'status']],
})
model['relationships'].append({'name': 'review_request_order_line', 'from': 'review_requests', 'to': 'order_lines', 'from_columns': ['line_id'], 'to_columns': ['line_id'], 'cardinality': 'ManyToOne'})
write_yaml('procurement.semantic_model.yaml', model)

ontology = yaml.safe_load((ROOT / 'sources/procurement_fulfillment.ontology.yaml').read_text())
ontology['description'] += ' Local review-request extension for the Actions discussion.'
ontology['concepts'].append({'name': 'ReviewRequestId', 'type': 'ValueType', 'extends': ['String'], 'description': 'Service-assigned unique review request identifier.'})
ontology['concepts'].append({
    'name': 'OverReceiptReviewRequest', 'type': 'EntityType', 'identify_by': ['id'],
    'relationships': [
        {'name': 'id', 'roles': [{'concept': 'ReviewRequestId'}], 'multiplicity': 'OneToOne', 'verbalizes': ['{OverReceiptReviewRequest} has identifier {ReviewRequestId}']},
        {'name': 'order_line', 'roles': [{'concept': 'PurchaseOrderLine'}], 'multiplicity': 'ManyToOne', 'verbalizes': ['{OverReceiptReviewRequest} concerns {PurchaseOrderLine}']},
        {'name': 'reason', 'roles': [{'concept': 'String'}], 'multiplicity': 'ManyToOne', 'verbalizes': ['{OverReceiptReviewRequest} records reason {String}']},
        {'name': 'status', 'roles': [{'concept': 'String'}], 'multiplicity': 'ManyToOne', 'verbalizes': ['{OverReceiptReviewRequest} has status {String}']},
    ],
})
write_yaml('procurement.ontology.yaml', ontology)

# Mapping is intentionally left out: #871 binds directly to service targets and does not
# invert query mappings for execution. Existing #876 mapping remains upstream evidence.

for host in ['semantic', 'ontology']:
    is_model = host == 'semantic'
    ref_key = 'semantic_model_ref' if is_model else 'ontology_ref'
    doc_name = f'procurement_review_{host}_actions'
    ref = {'name': model['name'] if is_model else ontology['name'], 'iri': './procurement.semantic_model.yaml' if is_model else './procurement.ontology.yaml'}
    constraints = [
        {'name': 'OrderLineRequiresOverReceiptReview', 'description': 'Confirmed line with accepted quantity strictly above 105% of ordered quantity; 5% is the sample threshold.',
         ('datasets' if is_model else 'concepts'): ['order_lines' if is_model else 'PurchaseOrderLine'],
         'expression': {'sql': "order_lines.status = 'confirmed' AND order_lines.accepted_qty > 1.05 * order_lines.ordered_qty"} if is_model else "PurchaseOrderLine.status == 'confirmed' and PurchaseOrderLine.accepted_quantity > 1.05 * PurchaseOrderLine.ordered_quantity"},
        {'name': 'RequesterMayRequestReview', 'description': 'The runtime authorizes this caller for the selected supplier and request operation.',
         'external_ref': {'uri': 'urn:example:procurement:request-review-authority', 'version': 'local-demo-1'}},
        {'name': 'ReviewIsPending', 'description': 'Only a pending review request can be withdrawn.',
         ('datasets' if is_model else 'concepts'): ['review_requests' if is_model else 'OverReceiptReviewRequest'],
         'expression': {'sql': "review_requests.status = 'pending'"} if is_model else "OverReceiptReviewRequest.status == 'pending'"},
        {'name': 'RequesterMayWithdraw', 'description': 'The runtime permits the original requester to withdraw an unprocessed review.',
         'external_ref': {'uri': 'urn:example:procurement:withdraw-review-authority', 'version': 'local-demo-1'}},
    ]
    request_parameters = [
        ({'name': 'line_id', 'field': 'order_lines.line_id'} if is_model else {'name': 'order_line', 'concept': 'PurchaseOrderLine'}) | {'description': 'Purchase order line selected for review.'},
        ({'name': 'reason', 'datatype': 'String'} if is_model else {'name': 'reason', 'concept': 'String'}) | {'description': 'Explanation to record with the review request.'},
    ]
    withdraw_parameters = [
        ({'name': 'request_id', 'field': 'review_requests.request_id'} if is_model else {'name': 'review_request', 'concept': 'OverReceiptReviewRequest'}) | {'description': 'Existing review request to withdraw.'},
        ({'name': 'reason', 'datatype': 'String'} if is_model else {'name': 'reason', 'concept': 'String'}) | {'description': 'Reason for withdrawing this pending request.'},
    ]
    actions = [
        {'name': 'RequestOverReceiptReview', 'description': 'Create a review request; accepted quantity and the derived needs_review flag do not change.',
         'parameters': request_parameters,
         'affects': [({'dataset': 'review_requests'} if is_model else {'concept': 'OverReceiptReviewRequest'}) | {'operation': 'create'}],
         'preconditions': ['OrderLineRequiresOverReceiptReview', 'RequesterMayRequestReview']},
        {'name': 'WithdrawOverReceiptReview', 'description': 'Withdraw an existing pending request. Preserve the record and its audit history.',
         'parameters': withdraw_parameters,
         'affects': [({'dataset': 'review_requests', 'fields': ['status']} if is_model else {'concept': 'OverReceiptReviewRequest', 'relationships': ['status']}) | {'operation': 'modify'}],
         'preconditions': ['ReviewIsPending', 'RequesterMayWithdraw']},
    ]
    write_yaml(f'procurement.{host}.actions.yaml', {'version': '0.3.0.dev0', 'name': doc_name, ref_key: ref, 'constraints': constraints, 'actions': actions})
    bindings = []
    for action_name, tool_name, pm in [
        ('RequestOverReceiptReview', 'request_over_receipt_review', {'line_id' if is_model else 'order_line': 'purchase_order_line_id'}),
        ('WithdrawOverReceiptReview', 'withdraw_over_receipt_review', {'request_id' if is_model else 'review_request': 'review_request_id'}),
    ]:
        bindings.append({'name': action_name, 'target': {
            'mcp': {'server': 'https://procurement.example.com/mcp', 'tool': tool_name, 'parameter_map': pm},
            'security': {'scheme': 'oauth2', 'scopes': ['procurement.reviews.write']},
        }})
    write_yaml(f'procurement.{host}.binding.mock.yaml', {'version': '0.3.0.dev0', 'name': f'procurement_{host}_mock', 'actions_ref': {'name': doc_name, 'iri': f'./procurement.{host}.actions.yaml'}, 'actions': bindings})

governance = {
    'profile_kind': 'local_demonstration_only', 'profile_version': 2,
    'status': 'Not an official Ossie governance profile or schema.',
    'execution': 'In-memory Python function calls; no MCP server or production integration.',
    'threshold': {'over_receipt_ratio': '1.05', 'comparison': 'strictly_greater', 'quantity_basis': 'accepted cumulative quantity in base units', 'business_status': 'Illustrative 5%; needs business owner confirmation.'},
    'caller_policy': {'required_role': 'procurement_buyer', 'supplier_scope': 'checked against target line', 'withdrawal': 'original requester only; pending state only'},
    'failure_policy': {'missing_or_ambiguous_entity': 'reject', 'rule_evaluation_error': 'reject', 'stale_revision': 'reject', 'missing_binding': 'not_performable', 'target_schema_unavailable': 'reject'},
    'idempotency': {'transport_only': True, 'scope': ['actor_id', 'actions_document', 'host_type', 'host_name', 'action', 'key'], 'definition_revision': 'hash of action document, host document, binding profile, target input schema and local consumer/governance contract', 'same_key_same_payload': 'return stored outcome only for the same definition revision and currently allowed supplier scope', 'same_key_different_payload': 'reject', 'same_key_different_definition_revision': 'reject; do not treat a changed revision as a new idempotency namespace', 'retention': 'in-memory for one test session, no durable TTL guarantee', 'unknown_outcome': 'query with the original operation_ref and key; no blind retry'},
    'evidence': ['operation_ref', 'definition_revision', 'actor_id', 'supplier_scope', 'line_snapshot', 'line_revision', 'rule_results', 'request_id', 'outcome'],
    'non_claims': ['production atomicity', 'distributed concurrency', 'durable idempotency', 'MCP protocol integration', 'official Actions validator conformance', 'actual approval of excess receipt'],
}
write_yaml('governance.local.yaml', governance)

schemas = {
    'request_over_receipt_review': {'type': 'object', 'properties': {'purchase_order_line_id': {'type': 'string', 'minLength': 1}, 'reason': {'type': 'string', 'minLength': 1}}, 'required': ['purchase_order_line_id', 'reason'], 'additionalProperties': False},
    'withdraw_over_receipt_review': {'type': 'object', 'properties': {'review_request_id': {'type': 'string', 'minLength': 1}, 'reason': {'type': 'string', 'minLength': 1}}, 'required': ['review_request_id', 'reason'], 'additionalProperties': False},
}
(FIX / 'mcp_input_schemas.json').write_text(json.dumps(schemas, indent=2) + '\n')

samples = [
    {'line_id': row[0], 'supplier_code': row[1], 'status': row[2], 'planned_receipt_date': row[3], 'ordered_qty': row[4], 'accepted_qty': row[5], 'item_code': 'M01', 'revision': 1}
    for row in [('A','V01','confirmed','2026-11-01',100,90),('B','V01','confirmed','2026-11-30',50,55),('C','V01','received','2026-11-15',20,0),('D','V02','confirmed','2026-11-15',100,105),('E','V01','confirmed','2026-12-01',10,15),('F','V01','confirmed','2026-10-31',0,0)]
]
(FIX / 'sample_lines.json').write_text(json.dumps(samples, indent=2) + '\n')

# Sources and host schemas are bundled at exact commits. Rebuilding is offline and
# does not substitute a mutable neighbouring checkout for the reviewed schemas.
manifest = {
    'review_date': '2026-12-14',
    'official_host_schema_commit': '753db348f3f1c574433d031fc0b70d32e020066b',
    'procurement_example_commit': 'a41a7f859104b7feb3921ba9ceab288c827eb287',
    'procurement_sample_facts_unchanged': True,
    'actions_draft_commit': '1cb756f3e77a754121fb3d966cab7af2d7d91552',
    'actions_status': 'PR #871 ready for review, unmerged; proposed specification and author candidate, not a formal Actions standard',
    'reviewed_upstream_main': '753db348f3f1c574433d031fc0b70d32e020066b',
    'actions_candidate': {'repo': 'purvaja10-source/ossie', 'branch': 'actions-schema-validator', 'commit': 'c6a620301f6709f79408bb854b76dea28795e358', 'announcement': 'https://github.com/apache/ossie/pull/871#issuecomment-7605082348', 'status': 'author candidate; not merged into Apache main'},
    'adapted_validator_base_commit': 'c78c60efedf57c9fe8b2ea1f54baf20b66774633',
    'ontology_rename': {'pr': 850, 'merge_commit': 'aaa49bc0b9aeef121d537ec2d83dcc623db1a49b', 'status': 'merged; declarations use concepts/name; references retain concept'},
    'consumer_source_archive': {'name': 'OSSIE_Action_Case_P0_20261211.zip', 'sha256': '2ec6ba67838e1d7bce8e5a9a3d3f7550011b70f39db672bf8d939bc3121aed06', 'status': 'historical source; this rebuild is independently revalidated'},
    'urls': [
        'https://github.com/apache/ossie/pull/871',
        'https://github.com/apache/ossie/pull/876',
        'https://github.com/apache/ossie/pull/850',
        'https://github.com/purvaja10-source/ossie/blob/1cb756f3e77a754121fb3d966cab7af2d7d91552/core-spec/actions.md',
        'https://github.com/apache/ossie/blob/753db348f3f1c574433d031fc0b70d32e020066b/ontology/ontology.json',
        'https://github.com/apache/ossie/pull/871#issuecomment-7684164832',
        'https://lists.apache.org/thread/fdo1lxy0h9p19jm26w256xxfxjtpl9y8',
    ],
}
(ROOT / 'source_manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
print('Built 6 host/action/binding YAML files, local governance, MCP input schemas, source manifest and sample facts.')
