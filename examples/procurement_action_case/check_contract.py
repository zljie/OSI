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

"""Limited fixture checker against selected clauses of draft #871.

This is NOT Apache Ossie's validator or an implementation of full Actions conformance.
It validates only the supplied vocabulary, scalar parameters and MCP bindings. It does
not implement a general ontology expression parser, SQL targets or arbitrary host
inheritance. Upstream host schemas are checked separately by verify_host_schemas().
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parent
FIX = ROOT / 'fixtures'
BUILTINS = {'String': 'string', 'Integer': 'integer', 'Decimal': 'number', 'Boolean': 'boolean', 'Date': 'string'}
IDENTIFIER = re.compile(r'^[A-Za-z][A-Za-z0-9_]*$')
UNRESOLVED_SCHEMA_KEYS = {'$ref', '$dynamicRef', 'allOf', 'anyOf', 'oneOf', 'not', 'if', 'then', 'else', 'dependentSchemas'}
SCALAR_SCHEMA_TYPES = {'string', 'integer', 'number', 'boolean'}


def load_fixture(host):
    action = yaml.safe_load((FIX / f'procurement.{host}.actions.yaml').read_text())
    binding = yaml.safe_load((FIX / f'procurement.{host}.binding.mock.yaml').read_text())
    host_path = FIX / ('procurement.semantic_model.yaml' if host == 'semantic' else 'procurement.ontology.yaml')
    return action, binding, yaml.safe_load(host_path.read_text())


def check_contract(doc, profile, host, input_schemas=None):
    """Return (Appendix-A clause, detail) pairs for the supported fixture subset."""
    errors = []
    def add(code, text):
        errors.append((code, text))
    refs = [key for key in ['semantic_model_ref', 'ontology_ref'] if key in doc]
    if len(refs) != 1:
        return [('A1', 'Exactly one host reference is required.')]
    is_model = refs[0] == 'semantic_model_ref'
    expected_file = './procurement.semantic_model.yaml' if is_model else './procurement.ontology.yaml'
    if doc[refs[0]].get('name') != host.get('name') or doc[refs[0]].get('iri') != expected_file:
        add('A1', 'Host reference does not resolve to the supplied host.')
    dataset_fields = {d['name']: {f['name']: f.get('datatype') for f in d['fields']} for d in host.get('datasets', [])}
    declarations = host.get('concepts', [])
    if not is_model and (
        'ontology' in host or not isinstance(declarations, list) or not declarations
        or any(not isinstance(c, dict) or not c.get('name') or 'concept' in c for c in declarations)
    ):
        return [('LOCAL_HOST_FORMAT', 'Use concepts/name declarations; concept remains a reference key.')]
    concepts = {c['name']: c for c in declarations}
    concept_rels = {n: {r['name']: r for r in c.get('relationships', [])} for n, c in concepts.items()}
    known = dataset_fields if is_model else concepts
    def concept_type(name):
        if name in BUILTINS:
            return BUILTINS[name]
        c = concepts.get(name, {})
        if c.get('type') == 'ValueType':
            parents = c.get('extends', [])
            return BUILTINS.get(parents[0]) if len(parents) == 1 else None
        ids = c.get('identify_by', [])
        if len(ids) != 1:
            return None
        rel = concept_rels.get(name, {}).get(ids[0], {})
        roles = rel.get('roles', [])
        if len(roles) != 1:
            return None
        target = roles[0].get('concept')
        if target in BUILTINS:
            return BUILTINS[target]
        target_c = concepts.get(target, {})
        if target_c.get('type') != 'ValueType':
            return None
        parents = target_c.get('extends', [])
        return BUILTINS.get(parents[0]) if len(parents) == 1 else None
    def param_type(p):
        if is_model and 'field' in p:
            parts = p['field'].split('.')
            return BUILTINS.get(dataset_fields.get(parts[0], {}).get(parts[1])) if len(parts) == 2 else None
        return BUILTINS.get(p.get('datatype')) if is_model else concept_type(p.get('concept'))
    forbidden = {'concept', 'concepts', 'relationships'} if is_model else {'dataset', 'datasets', 'fields', 'field', 'datatype'}
    def walk(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in forbidden:
                    add('A4', f'Host-incompatible key: {key}')
                if key not in {'nonportable_extensions', 'ai_context'}:
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk({'actions': doc.get('actions', []), 'constraints': doc.get('constraints', [])})

    constraints = doc.get('constraints', [])
    names = [c.get('name') for c in constraints]
    if len(set(names)) != len(names) or any(not c.get('description') or not c.get('name') for c in constraints):
        add('H1', 'Constraint names must be unique and described.')
    for c in constraints:
        for name in c.get('datasets' if is_model else 'concepts', []):
            if name not in known:
                add('H2', f'Unknown constraint subject {name}')
        expression = c.get('expression')
        if expression is not None:
            if (is_model and (not isinstance(expression, dict) or not expression.get('sql'))) or (not is_model and (not isinstance(expression, str) or not expression.strip())):
                add('H5', 'Expression has the wrong host form.')
            else:
                text = expression['sql'] if is_model else expression
                # This only checks the simple qualified references used in this package.
                for owner, field in re.findall(r'\b([A-Za-z][A-Za-z0-9_]*)\.([A-Za-z][A-Za-z0-9_]*)\b', text):
                    available = dataset_fields.get(owner, {}) if is_model else concept_rels.get(owner, {})
                    if field not in available:
                        add('H3', f'Unknown expression reference {owner}.{field}')
        if 'external_ref' in c:
            er = c['external_ref']
            if not (er if isinstance(er, str) else er.get('uri')):
                add('H4', 'External rule reference requires a URI.')

    actions = doc.get('actions', [])
    action_names = [a.get('name') for a in actions]
    if len(set(action_names)) != len(action_names) or any(not isinstance(n, str) or not IDENTIFIER.fullmatch(n) for n in action_names):
        add('B1', 'Action names must be unique identifiers.')
    for a in actions:
        if 'target' in a:
            add('B3', 'Target is forbidden in an actions document.')
        if any(n not in names for n in a.get('preconditions', [])):
            add('B2', 'Undeclared precondition.')
        params = a.get('parameters', [])
        pn = [p.get('name') for p in params]
        if len(set(pn)) != len(pn):
            add('C4', 'Duplicate parameter name.')
        by_type = {}
        for p in params:
            if p.get('required') is False or 'default' in p:
                add('LOCAL_PARAMETER_MODE_UNSUPPORTED', 'The fixture consumer supports required parameters only; optional arguments and default injection are not implemented.')
            if p.get('required') is True and 'default' in p:
                add('C5', 'Required parameter also declares default.')
            if is_model:
                if 'field' in p:
                    if 'datatype' in p:
                        add('C3', 'Projected parameter restates datatype.')
                    if param_type(p) is None:
                        add('C1', 'Projected field not found or unsupported by this checker.')
                elif p.get('datatype') in dataset_fields:
                    add('C2', 'Dataset name used as datatype.')
                elif p.get('datatype') not in BUILTINS:
                    add('C1', 'Unknown datatype in the supported fixture subset.')
                signature = ('field', p['field']) if 'field' in p else ('datatype', p.get('datatype'))
            else:
                cn = p.get('concept')
                if cn not in concepts and cn not in BUILTINS:
                    add('C1', 'Unknown concept.')
                elif concepts.get(cn, {}).get('type') == 'EntityType' and concept_type(cn) is None:
                    add('C2', 'Entity must have one value-typed identifying relationship.')
                signature = ('concept', cn)
            by_type.setdefault(signature, []).append(p.get('description'))
        for descriptions in by_type.values():
            if len(descriptions) > 1 and (any(not d for d in descriptions) or len(set(descriptions)) != len(descriptions)):
                add('C4', 'Same-type parameters require distinct descriptions.')
        pairs = []
        for affected in a.get('affects', []):
            k = 'dataset' if is_model else 'concept'
            target = affected.get(k)
            pairs.append((target, affected.get('operation')))
            if target not in known:
                add('D1', f'Unknown affected object {target}')
            fieldkey = 'fields' if is_model else 'relationships'
            available = dataset_fields.get(target, {}) if is_model else concept_rels.get(target, {})
            if any(n not in available for n in affected.get(fieldkey, [])):
                add('D2', 'Unknown affected field or relationship.')
            if affected.get('operation') == 'delete' and fieldkey in affected:
                add('D3', 'Delete cannot narrow to fields or relationships.')
        if len(pairs) != len(set(pairs)):
            add('D4', 'Duplicate affects entry.')

    if profile.get('actions_ref', {}).get('name') != doc.get('name'):
        add('A3', 'Binding references the wrong actions document.')
    # The sample checker knows the local document layout, unlike a general
    # Actions consumer that can resolve arbitrary IRIs.
    binding_ref = profile.get('actions_ref', {})
    iri = binding_ref.get('iri') if isinstance(binding_ref, dict) else None
    expected_actions = (FIX / ('procurement.semantic.actions.yaml' if is_model else
                               'procurement.ontology.actions.yaml')).resolve()
    try:
        local_binding = (isinstance(iri, str) and bool(iri.strip())
                         and not Path(iri).is_absolute()
                         and (FIX / iri).resolve() == expected_actions)
    except (OSError, ValueError, RuntimeError):
        local_binding = False
    if not local_binding:
        add('LOCAL_BINDING_REFERENCE_UNSUPPORTED', 'This fixture binding must refer to its local Actions document.')
    bound = [a.get('name') for a in profile.get('actions', [])]
    if len(bound) != len(set(bound)) or any(n not in action_names for n in bound):
        add('A3', 'Binding names unknown or repeated action.')
    lookup = {a.get('name'): a for a in actions}
    for b in profile.get('actions', []):
        if set(b) - {'name', 'target'}:
            add('A2', 'Binding restates the logical contract.')
        target = b.get('target', {})
        protocols = [p for p in ['mcp','http','grpc','sql'] if p in target]
        if len(protocols) > 1 or (not protocols and not target.get('nonportable_extensions')):
            add('G1', 'Binding must select one target protocol or a vendor callable.')
        if 'mcp' not in target:
            continue  # Non-MCP targets are outside this fixture checker's supported scope.
        mcp = target['mcp']
        if not mcp.get('server') or not mcp.get('tool'):
            add('G2', 'MCP coordinates required.')
        security = target.get('security', {})
        if set(security) - {'scheme', 'scopes'} or not isinstance(security.get('scopes', []), list) or any(not isinstance(s, str) for s in security.get('scopes', [])):
            add('G8', 'Invalid descriptive security metadata.')
        action = lookup.get(b.get('name'), {})
        params = action.get('parameters', [])
        pnames = [p.get('name') for p in params]
        mapping = mcp.get('parameter_map', {})
        wires = [mapping.get(n, n) for n in pnames]
        if any(k not in pnames or not v for k,v in mapping.items()) or len(set(wires)) != len(wires):
            add('G3', 'Invalid parameter map or duplicate wire name.')
        if input_schemas is not None:
            target_schema = input_schemas.get(mcp.get('tool'))
            if target_schema is None:
                add('LOCAL_TARGET_SCHEMA_UNAVAILABLE', 'The supplied target schema registry has no entry for this tool; target compatibility is unverified.')
                continue
            try:
                Draft202012Validator.check_schema(target_schema)
            except SchemaError as exc:
                add('LOCAL_TARGET_SCHEMA_INVALID', f'Target schema cannot be checked: {type(exc).__name__}')
                continue
            if not isinstance(target_schema, dict) or target_schema.get('type') != 'object':
                add('LOCAL_TARGET_SCHEMA_UNSUPPORTED', 'This checker supports object input schemas only.')
                continue
            if UNRESOLVED_SCHEMA_KEYS.intersection(target_schema):
                add('LOCAL_TARGET_SCHEMA_UNSUPPORTED', 'Referenced or composed root input schemas are not resolved by this checker.')
                continue
            properties = target_schema.get('properties', {})
            missing = set(target_schema.get('required', [])) - set(wires)
            if missing:
                add('G4', f'Required target inputs have no action parameter: {sorted(missing)}')
            if target_schema.get('additionalProperties') is False:
                unexpected = set(wires) - set(properties)
                if unexpected:
                    add('G4', f'Target schema forbids mapped inputs: {sorted(unexpected)}')
            for p in params:
                w = mapping.get(p.get('name'), p.get('name'))
                property_schema = properties.get(w, {})
                if not isinstance(property_schema, dict):
                    add('LOCAL_TARGET_SCHEMA_UNSUPPORTED', f'{w} is outside the supported scalar property schemas.')
                    continue
                expected = property_schema.get('type')
                if UNRESOLVED_SCHEMA_KEYS.intersection(property_schema) or not isinstance(expected, str) or expected not in SCALAR_SCHEMA_TYPES:
                    add('LOCAL_TARGET_SCHEMA_UNSUPPORTED', f'{w} needs an explicit supported scalar type; references and composition are not resolved by this checker.')
                    continue
                actual = param_type(p)
                if expected and actual and expected != actual:
                    add('G4', f'Type mismatch for {w}: {actual} -> {expected}')
    return errors


def verify_host_schemas():
    """Apply the pinned official JSON Schemas, only to the two host documents."""
    core = json.loads((ROOT / 'schema/ossie-schema.json').read_text())
    ontology = json.loads((ROOT / 'schema/ontology.json').read_text())
    registry = Registry().with_resources([
        (core['$id'], Resource.from_contents(core)),
        (ontology['$id'], Resource.from_contents(ontology)),
    ])
    reports = []
    for filename, schema in [('procurement.semantic_model.yaml',core),('procurement.ontology.yaml',ontology)]:
        data = yaml.safe_load((FIX / filename).read_text())
        errors = sorted(Draft202012Validator(schema, registry=registry).iter_errors(data), key=lambda e: str(e.path))
        reports.append({'file': filename, 'schema': schema['$id'], 'errors': [e.message for e in errors]})
    return reports


if __name__ == '__main__':
    input_schemas = json.loads((FIX / 'mcp_input_schemas.json').read_text())
    output = {'checker': 'local limited fixture checker; not an official Actions validator', 'official_host_schema_results': verify_host_schemas(), 'draft_action_contract_results': {h: check_contract(*load_fixture(h), input_schemas) for h in ['semantic','ontology']}}
    print(json.dumps(output, indent=2))
    raise SystemExit(1 if any(r['errors'] for r in output['official_host_schema_results']) or any(output['draft_action_contract_results'].values()) else 0)
