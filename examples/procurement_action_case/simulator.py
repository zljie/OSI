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

"""A local in-memory consumer demonstration, not an MCP server or an Ossie runtime.

The Actions documents describe operations. This explicitly separate consumer performs
sample checks and writes only to Python dictionaries. No network calls are made.
"""
from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import RLock

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parent
FIX = ROOT / 'fixtures'
CONSUMER_REVISION = 'local-demo-7'
DEFINITION_SOURCE = 'actions-draft=1cb756f3e77a754121fb3d966cab7af2d7d91552'


class Rejected(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class UnknownOutcome(Exception):
    """The caller lost the response; lookup must precede any retry decision."""

    def __init__(self, operation_ref):
        self.operation_ref = copy.deepcopy(operation_ref)
        super().__init__('Response lost after a simulated commit; query the exact operation reference and original key.')


def decimal_quantity(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise Rejected('EVALUATION_FAILED') from exc
    if not result.is_finite() or result < 0:
        raise Rejected('EVALUATION_FAILED')
    return result


def requires_review(line: dict) -> bool:
    """Exactly the sample predicate, including its strict > boundary."""
    try:
        return line['status'] == 'confirmed' and decimal_quantity(line['accepted_qty']) > Decimal('1.05') * decimal_quantity(line['ordered_qty'])
    except KeyError as exc:
        raise Rejected('EVALUATION_FAILED') from exc


def sample_report(lines: list[dict]) -> dict:
    selected = [r for r in lines if r['supplier_code'] == 'V01' and '2026-11-01' <= r['planned_receipt_date'] < '2026-12-01' and r['status'] == 'confirmed']
    accepted = sum((decimal_quantity(r['accepted_qty']) for r in selected), Decimal(0))
    ordered = sum((decimal_quantity(r['ordered_qty']) for r in selected), Decimal(0))
    return {'eligible_lines': len(selected), 'accepted_units': str(accepted), 'ordered_units': str(ordered), 'fulfillment_pct': str((100 * accepted / ordered).quantize(Decimal('0.01'))) if ordered else None, 'review_candidates': [r['line_id'] for r in selected if requires_review(r)]}


class MockConsumer:
    def __init__(self, fixture_root=None):
        self.fixture_root = Path(fixture_root) if fixture_root is not None else FIX
        self.lines = json.loads((self.fixture_root / 'sample_lines.json').read_text())
        self.requests: dict[str, dict] = {}
        self.outcomes: dict[tuple, dict] = {}
        self.audit: list[dict] = []
        self.write_count = 0
        self.lock = RLock()
        self.rule_evaluator_available = True

    def _find_line(self, line_id):
        matches = [line for line in self.lines if line['line_id'] == line_id]
        if len(matches) != 1:
            raise Rejected('TARGET_NOT_UNIQUE')
        return matches[0]

    def _check_context(self, envelope):
        actor = envelope.get('actor_id')
        roles = envelope.get('roles')
        if (not isinstance(actor, str) or not actor.strip()
                or not isinstance(roles, list)
                or not all(isinstance(role, str) and role.strip() for role in roles)
                or 'procurement_buyer' not in roles):
            raise Rejected('NOT_AUTHORIZED')
        scope = envelope.get('supplier_scope')
        if (not isinstance(scope, list)
                or not all(isinstance(supplier, str) and supplier.strip() for supplier in scope)):
            raise Rejected('SUPPLIER_NOT_AUTHORIZED')
        if not isinstance(envelope.get('idempotency_key'), str) or not envelope['idempotency_key'].strip():
            raise Rejected('IDEMPOTENCY_KEY_REQUIRED')
        if not self.rule_evaluator_available:
            raise Rejected('EVALUATION_FAILED')

    def _check_line_authority(self, line, envelope):
        if line['supplier_code'] not in envelope.get('supplier_scope', []):
            raise Rejected('SUPPLIER_NOT_AUTHORIZED')

    def _check_revision(self, entity, envelope):
        if envelope.get('expected_revision') != entity.get('revision'):
            raise Rejected('STALE_REVISION')

    @staticmethod
    def _check_target_identity(host, action, target, host_document):
        """Fail closed on an identity contract this scalar mock cannot implement.

        This is a local consumer capability check, not an Actions specification
        rule. A unique match in a small sample cannot establish that an identifier
        is complete under an edited host model.
        """
        def reject():
            raise Rejected('TARGET_IDENTITY_UNSUPPORTED')

        # Both operations depend on line identity; the created/retrieved review
        # request also uses a single stable identifier in this demonstration.
        def named(items, name):
            if not isinstance(items, list):
                reject()
            matches = [x for x in items if isinstance(x, dict) and x.get('name') == name]
            if len(matches) != 1:
                reject()
            return matches[0]

        if host == 'semantic':
            for dataset_name, key in (('order_lines', 'line_id'), ('review_requests', 'request_id')):
                dataset = named(host_document.get('datasets'), dataset_name)
                field = named(dataset.get('fields'), key)
                if field.get('datatype') != 'String':
                    reject()
                unique_keys = dataset.get('unique_keys', [])
                if not isinstance(unique_keys, list):
                    reject()
                if dataset.get('primary_key') != [key] and [key] not in unique_keys:
                    reject()
            projection_key = 'field'
            bindings = {
                'RequestOverReceiptReview': ('line_id', 'order_lines.line_id', 'request_over_receipt_review', 'purchase_order_line_id'),
                'WithdrawOverReceiptReview': ('request_id', 'review_requests.request_id', 'withdraw_over_receipt_review', 'review_request_id'),
            }
        else:
            concepts = host_document.get('concepts')
            for name, value_type in (('PurchaseOrderLine', 'String'), ('OverReceiptReviewRequest', 'ReviewRequestId')):
                entity = named(concepts, name)
                if (entity.get('type') != 'EntityType' or entity.get('extends') or
                        entity.get('identify_by') != ['id']):
                    reject()
                identifier = named(entity.get('relationships'), 'id')
                if (identifier.get('multiplicity') != 'OneToOne' or
                        identifier.get('roles') != [{'concept': value_type}]):
                    reject()
            request_id = named(concepts, 'ReviewRequestId')
            if request_id.get('type') != 'ValueType' or request_id.get('extends') != ['String']:
                reject()
            projection_key = 'concept'
            bindings = {
                'RequestOverReceiptReview': ('order_line', 'PurchaseOrderLine', 'request_over_receipt_review', 'purchase_order_line_id'),
                'WithdrawOverReceiptReview': ('review_request', 'OverReceiptReviewRequest', 'withdraw_over_receipt_review', 'review_request_id'),
            }
        expected = bindings.get(action.get('name'))
        if expected is None:
            reject()
        parameter, projection, tool, wire_name = expected
        if target.get('tool') != tool:
            reject()
        params = action.get('parameters')
        if not isinstance(params, list) or len(params) != 2:
            reject()
        identity = named(params, parameter)
        reason = named(params, 'reason')
        if identity.get(projection_key) != projection:
            reject()
        if reason.get('datatype' if host == 'semantic' else 'concept') != 'String':
            reject()
        mapping = target.get('parameter_map', {})
        if not isinstance(mapping, dict) or set(mapping) - {parameter, 'reason'}:
            reject()
        if mapping.get(parameter, parameter) != wire_name or mapping.get('reason', 'reason') != 'reason':
            reject()

    @staticmethod
    def _check_executable_contract(host, action, document, governance):
        """Reject revisions the hard-coded evaluator cannot implement.

        Content hashes prevent stale receipt replay, but they do not implement
        changed rules. This deliberately finite adapter recognises only the
        executable portions of its two sample operations. Descriptive edits are
        allowed. No general-purpose expression evaluation or authority is implied.
        """
        def reject():
            raise Rejected('EXECUTION_CONTRACT_UNSUPPORTED')

        if host == 'semantic':
            object_key, field_key = 'dataset', 'fields'
            target_object = 'review_requests'
            request_rule = {
                'name': 'OrderLineRequiresOverReceiptReview',
                'datasets': ['order_lines'],
                'expression': {'sql': "order_lines.status = 'confirmed' AND order_lines.accepted_qty > 1.05 * order_lines.ordered_qty"},
            }
            pending_rule = {
                'name': 'ReviewIsPending', 'datasets': ['review_requests'],
                'expression': {'sql': "review_requests.status = 'pending'"},
            }
        else:
            object_key, field_key = 'concept', 'relationships'
            target_object = 'OverReceiptReviewRequest'
            request_rule = {
                'name': 'OrderLineRequiresOverReceiptReview',
                'concepts': ['PurchaseOrderLine'],
                'expression': "PurchaseOrderLine.status == 'confirmed' and PurchaseOrderLine.accepted_quantity > 1.05 * PurchaseOrderLine.ordered_quantity",
            }
            pending_rule = {
                'name': 'ReviewIsPending', 'concepts': ['OverReceiptReviewRequest'],
                'expression': "OverReceiptReviewRequest.status == 'pending'",
            }

        def authority(name, uri):
            return {'name': name, 'external_ref': {'uri': uri, 'version': 'local-demo-1'}}

        if action.get('name') == 'RequestOverReceiptReview':
            expected = [request_rule, authority('RequesterMayRequestReview',
                         'urn:example:procurement:request-review-authority')]
            effects = [{object_key: target_object, 'operation': 'create'}]
        elif action.get('name') == 'WithdrawOverReceiptReview':
            expected = [pending_rule, authority('RequesterMayWithdraw',
                         'urn:example:procurement:withdraw-review-authority')]
            effects = [{object_key: target_object, field_key: ['status'], 'operation': 'modify'}]
        else:
            reject()
        expected_names = [item['name'] for item in expected]
        preconditions = action.get('preconditions')
        if (not isinstance(preconditions, list) or len(preconditions) != len(expected_names)
                or not all(isinstance(x, str) for x in preconditions)
                or sorted(preconditions) != sorted(expected_names)
                or action.get('affects') != effects):
            reject()
        constraints = document.get('constraints')
        if not isinstance(constraints, list):
            reject()
        for rule in expected:
            matches = [item for item in constraints if isinstance(item, dict)
                       and item.get('name') == rule['name']]
            if len(matches) != 1:
                reject()
            actual = {k: v for k, v in matches[0].items() if k != 'description'}
            if actual != rule:
                reject()
        if not isinstance(governance, dict):
            reject()
        threshold = governance.get('threshold')
        if (not isinstance(threshold, dict)
                or threshold.get('over_receipt_ratio') != '1.05'
                or threshold.get('comparison') != 'strictly_greater'
                or threshold.get('quantity_basis') != 'accepted cumulative quantity in base units'
                or governance.get('caller_policy') != {
                    'required_role': 'procurement_buyer',
                    'supplier_scope': 'checked against target line',
                    'withdrawal': 'original requester only; pending state only',
                }):
            reject()

    def _load_operation(self, host, action_name):
        """Read one definition snapshot and compute its local content revision.

        The revision binds the logical document, host, selected profile, input schema
        and local consumer contract. It is local receipt metadata, not an Ossie field.
        """
        if host not in {'semantic', 'ontology'}:
            raise Rejected('NOT_PERFORMABLE')
        document_file = (self.fixture_root / f'procurement.{host}.actions.yaml').resolve()
        document = yaml.safe_load(document_file.read_text())
        profile = yaml.safe_load((self.fixture_root / f'procurement.{host}.binding.mock.yaml').read_text())
        # The finite local consumer only loads a known local Actions document.
        # A matching name cannot override a reference to a different document.
        ref = profile.get('actions_ref')
        iri = ref.get('iri') if isinstance(ref, dict) else None
        try:
            matches_document = (isinstance(iri, str) and bool(iri.strip())
                                and not Path(iri).is_absolute()
                                and document_file.is_relative_to(self.fixture_root.resolve())
                                and (self.fixture_root / iri).resolve() == document_file)
        except (OSError, ValueError, RuntimeError):
            matches_document = False
        if not matches_document:
            raise Rejected('HOST_REFERENCE_INVALID')
        actions = [a for a in document['actions'] if a['name'] == action_name]
        bindings = [a for a in profile['actions'] if a['name'] == action_name]
        if len(actions) != 1 or len(bindings) != 1:
            raise Rejected('NOT_PERFORMABLE')
        action, binding = actions[0], bindings[0]
        if any(p.get('required') is False or 'default' in p for p in action.get('parameters', [])):
            raise Rejected('PARAMETER_MODE_UNSUPPORTED')
        host_key = 'semantic_model_ref' if host == 'semantic' else 'ontology_ref'
        host_ref = document[host_key]
        host_file = (self.fixture_root / host_ref['iri']).resolve()
        if not host_file.is_relative_to(self.fixture_root.resolve()):
            raise Rejected('HOST_REFERENCE_INVALID')
        host_document = yaml.safe_load(host_file.read_text())
        if host_document['name'] != host_ref['name'] or profile['actions_ref']['name'] != document['name']:
            raise Rejected('HOST_REFERENCE_INVALID')
        target = binding.get('target', {}).get('mcp')
        if not isinstance(target, dict):
            raise Rejected('NOT_PERFORMABLE')
        schema = json.loads((self.fixture_root / 'mcp_input_schemas.json').read_text()).get(target.get('tool'))
        if schema is None:
            raise Rejected('TARGET_SCHEMA_UNAVAILABLE')
        self._check_target_identity(host, action, target, host_document)
        governance = yaml.safe_load((self.fixture_root / 'governance.local.yaml').read_text())
        self._check_executable_contract(host, action, document, governance)
        definition = {
            'actions_document': document, 'host_document': host_document,
            'binding_profile': profile, 'target_input_schema': schema,
            'consumer_revision': CONSUMER_REVISION,
            'governance_contract': governance,
        }
        revision = hashlib.sha256(json.dumps(definition, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        operation_ref = {
            'actions_document': document['name'], 'action': action_name,
            'host_type': host_key, 'host_name': host_ref['name'],
            'definition_revision': revision,
        }
        return action, target, schema, operation_ref

    def describe_action(self, host, action_name):
        """Return a local definition reference before planning a call."""
        return self._load_operation(host, action_name)[3]

    @staticmethod
    def _outcome_key(actor_id, operation_ref, idempotency_key):
        # Revision is deliberately checked inside the stable namespace below. Making
        # it a new key would silently turn a changed-definition retry into a new call.
        return (actor_id, operation_ref['actions_document'], operation_ref['host_type'],
                operation_ref['host_name'], operation_ref['action'], idempotency_key)

    def dispatch(self, host, action_name, parameters, envelope, *, lose_response=False):
        """Host parameters are renamed through the draft binding then locally dispatched.

        envelope is trusted test context. It is NOT a proposed Actions field and does
        not represent a real authenticated caller, durable idempotency or a real API.
        """
        if not isinstance(envelope, dict):
            raise Rejected('NOT_AUTHORIZED')
        # Capture the trusted local caller context once, rather than holding
        # a reference to caller-owned mutable role/supplier lists.
        envelope = copy.deepcopy(envelope)
        action, target, schema, operation_ref = self._load_operation(host, action_name)
        expected_definition = envelope.get('expected_definition_revision')
        if expected_definition is not None and expected_definition != operation_ref['definition_revision']:
            raise Rejected('DEFINITION_REVISION_CONFLICT')
        declared = {p['name'] for p in action.get('parameters', [])}
        if set(parameters) != declared:
            raise Rejected('PARAMETER_SHAPE')
        wire = {target.get('parameter_map', {}).get(k, k): v for k, v in parameters.items()}
        try:
            jsonschema.validate(wire, schema)
            if not wire['reason'].strip():
                raise Rejected('EMPTY_REASON')
        except (jsonschema.ValidationError, jsonschema.SchemaError) as exc:
            raise Rejected('TARGET_INPUT_SCHEMA') from exc
        with self.lock:
            self._check_context(envelope)
            key = self._outcome_key(envelope['actor_id'], operation_ref, envelope['idempotency_key'])
            payload = {'wire': wire, 'expected_revision': envelope.get('expected_revision')}
            fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            if key in self.outcomes:
                prior = self.outcomes[key]
                if prior['operation_ref'] != operation_ref:
                    raise Rejected('DEFINITION_REVISION_CONFLICT')
                if prior['fingerprint'] != fingerprint:
                    raise Rejected('IDEMPOTENCY_CONFLICT')
                self._check_line_authority(prior['evidence']['line_snapshot'], envelope)
                return copy.deepcopy(prior['result'])
            if target['tool'] == 'request_over_receipt_review':
                result, evidence = self._request(wire, envelope)
            elif target['tool'] == 'withdraw_over_receipt_review':
                result, evidence = self._withdraw(wire, envelope)
            else:
                raise Rejected('NOT_PERFORMABLE')
            result['operation_ref'] = copy.deepcopy(operation_ref)
            self.outcomes[key] = {'fingerprint': fingerprint, 'operation_ref': copy.deepcopy(operation_ref), 'evidence': copy.deepcopy(evidence), 'result': copy.deepcopy(result)}
            self.audit.append({'definition_revision': operation_ref['definition_revision'], 'definition_source': DEFINITION_SOURCE, 'operation_ref': copy.deepcopy(operation_ref), 'actor_id': envelope['actor_id'], 'supplier_scope': envelope['supplier_scope'], 'action': action_name, 'idempotency_key': envelope['idempotency_key'], 'request_id': result['request_id'], 'evidence': evidence, 'outcome': result['status']})
            if lose_response:
                raise UnknownOutcome(operation_ref)
            return copy.deepcopy(result)

    def _request(self, wire, envelope):
        line = self._find_line(wire['purchase_order_line_id'])
        self._check_line_authority(line, envelope)
        self._check_revision(line, envelope)
        if not requires_review(line):
            raise Rejected('OVER_RECEIPT_RULE_FALSE')
        if any(r['line_id'] == line['line_id'] and r['status'] == 'pending' for r in self.requests.values()):
            raise Rejected('OPEN_REVIEW_EXISTS')
        request_id = f'REV-{len(self.requests) + 1:04d}'
        self.requests[request_id] = {'request_id': request_id, 'line_id': line['line_id'], 'reason': wire['reason'], 'status': 'pending', 'requester_id': envelope['actor_id'], 'revision': 1}
        self.write_count += 1
        evidence = {'line_snapshot': copy.deepcopy(line), 'line_revision': line['revision'], 'checks': {'unique_target': True, 'supplier_authority': True, 'fresh_revision': True, 'strict_over_receipt': True}}
        return {'request_id': request_id, 'line_id': line['line_id'], 'status': 'pending', 'revision': 1}, evidence

    def _withdraw(self, wire, envelope):
        request = self.requests.get(wire['review_request_id'])
        if request is None:
            raise Rejected('TARGET_NOT_UNIQUE')
        line = self._find_line(request['line_id'])
        self._check_line_authority(line, envelope)
        self._check_revision(request, envelope)
        if request['requester_id'] != envelope['actor_id']:
            raise Rejected('NOT_ORIGINAL_REQUESTER')
        if request['status'] != 'pending':
            raise Rejected('REVIEW_NOT_PENDING')
        before = copy.deepcopy(request)
        request['status'] = 'withdrawn'
        request['revision'] += 1
        # Withdrawal reason is audit evidence; only status is a declared business write.
        self.write_count += 1
        evidence = {'request_before': before, 'line_snapshot': copy.deepcopy(line), 'withdrawal_reason': wire['reason'], 'checks': {'original_requester': True, 'pending': True, 'fresh_revision': True}}
        return {'request_id': request['request_id'], 'line_id': request['line_id'], 'status': request['status'], 'revision': request['revision']}, evidence

    def query_outcome(self, actor_id, action_name, idempotency_key, *, operation_ref):
        """Trusted local lookup by the original definition reference and request key.

        This is not a public endpoint or authentication design. Never resolve an old
        call against whichever definition happens to be current at lookup time.
        """
        if operation_ref.get('action') != action_name:
            raise Rejected('OUTCOME_DEFINITION_MISMATCH')
        item = self.outcomes.get(self._outcome_key(actor_id, operation_ref, idempotency_key))
        if item is not None and item['operation_ref'] != operation_ref:
            raise Rejected('OUTCOME_DEFINITION_MISMATCH')
        return copy.deepcopy(item['result']) if item else {'status': 'unknown', 'automatic_retry_allowed': False}


def test_context(key='request-B', actor='buyer-demo', supplier_scope=None, revision=1):
    return {'actor_id': actor, 'roles': ['procurement_buyer'], 'supplier_scope': ['V01', 'V02'] if supplier_scope is None else supplier_scope, 'idempotency_key': key, 'expected_revision': revision}


def request_params(host, line_id='B', reason='Acceptance exceeds the sample 5% threshold.'):
    return {'line_id' if host == 'semantic' else 'order_line': line_id, 'reason': reason}


if __name__ == '__main__':
    evidence = {'runtime': 'local in-memory simulation only', 'hosts': {}}
    for host in ['semantic', 'ontology']:
        consumer = MockConsumer()
        before = sample_report(consumer.lines)
        result = consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
        duplicate = consumer.dispatch(host, 'RequestOverReceiptReview', request_params(host), test_context())
        withdrawn = consumer.dispatch(host, 'WithdrawOverReceiptReview', {'request_id' if host == 'semantic' else 'review_request': result['request_id'], 'reason': 'Withdrawal demonstration.'}, test_context(key='withdraw-B'))
        evidence['hosts'][host] = {'report_before': before, 'created': result, 'duplicate': duplicate, 'withdrawn': withdrawn, 'report_after': sample_report(consumer.lines), 'write_count': consumer.write_count, 'audit': consumer.audit}
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
