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

"""Check actions documents and binding profiles against actions.md, Appendix A.

Each case changes one thing in the People fixtures (actions.md, section 6) and
expects only the named check to fail, as Appendix B asks.
"""

import copy
import json
import re
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
pytest.importorskip("jsonschema")

_REPO = Path(__file__).parents[2]
_EXAMPLES = _REPO / "examples"
_SPEC = spec_from_file_location("ossie_validate", Path(__file__).parents[1] / "validate.py")
assert _SPEC is not None and _SPEC.loader is not None
_VALIDATE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_VALIDATE)

ONTOLOGY_ACTIONS = "people.actions.yaml"
MODEL_ACTIONS = "people_hr.actions.yaml"
MCP_BINDING = "people.binding.hr_saas.yaml"
SQL_BINDING = "people_hr.binding.hr_db_prod.yaml"
needs_sqlglot = pytest.mark.skipif(not _VALIDATE.SQLGLOT_AVAILABLE, reason="sqlglot is not installed")


def _schema(name: str) -> dict:
    return json.loads((_REPO / "core-spec" / name).read_text())


def _example(name: str) -> dict:
    return yaml.safe_load((_EXAMPLES / name).read_text())


def _run(document: dict, base: Path = _EXAMPLES) -> list[str]:
    schema = _schema("binding.json" if "actions_ref" in document else "actions.json")
    return _VALIDATE.validate_document(document, schema, base)


def _failed(errors: list[str]) -> list[str]:
    """Return the check each blocking diagnostic names, or 'schema' for a schema error."""
    found = []
    for error in errors:
        if isinstance(error, _VALIDATE.ValidationWarning):
            continue
        if error.startswith("[Schema]"):
            found.append("schema")
        else:
            match = re.search(r"\(([A-H]\d)\)$", error)
            assert match, f"diagnostic names no check: {error}"
            found.append(match.group(1))
    return list(dict.fromkeys(found))


@pytest.mark.parametrize("name", [ONTOLOGY_ACTIONS, pytest.param(MODEL_ACTIONS, marks=needs_sqlglot), MCP_BINDING, SQL_BINDING])
def test_people_fixtures_pass(name):
    assert _run(_example(name)) == []


def test_schemas_are_valid():
    from jsonschema import Draft202012Validator

    Draft202012Validator.check_schema(_schema("actions.json"))
    Draft202012Validator.check_schema(_schema("binding.json"))


# Appendix B.2: each fails only the named check.


def test_n1_parameter_map_key_is_not_a_parameter():
    document = _example(MCP_BINDING)
    mapping = document["actions"][0]["target"]["mcp"]["parameter_map"]
    mapping["emp"] = mapping.pop("employee")
    assert _failed(_run(document)) == ["G3"]


def test_n2_compensating_action_is_not_declared():
    document = _example(MODEL_ACTIONS)
    document["actions"][0]["reversibility"]["compensating_action"] = "ReinstateEmployees"
    assert _failed(_run(document)) == ["E2"]


def test_n3_binding_restates_parameters():
    document = _example(SQL_BINDING)
    document["actions"][0]["parameters"] = [{"name": "employee_id", "datatype": "String"}]
    assert _failed(_run(document)) == ["schema"]


def test_n4_placeholder_is_not_a_parameter():
    document = _example(SQL_BINDING)
    statements = document["actions"][0]["target"]["sql"]["statements"]
    statements[0] = statements[0].replace("@employee_id", "@employee")
    assert _failed(_run(document)) == ["G5"]


def test_n5_two_hosts():
    document = _example(MODEL_ACTIONS)
    document["ontology_ref"] = {"name": "people"}
    assert _failed(_run(document)) == ["A1"]


def test_a1_no_host():
    document = _example(MODEL_ACTIONS)
    del document["semantic_model_ref"]
    assert _failed(_run(document)) == ["A1"]


def test_n6_semantic_model_key_on_an_ontology_host():
    document = _example(ONTOLOGY_ACTIONS)
    document["actions"][0]["affects"][0] = {"dataset": "EMPLOYEE_EXIT", "operation": "create"}
    assert _failed(_run(document)) == ["schema"]


# Appendix B.3: the C4 extra.


@pytest.mark.parametrize(
    ("description", "failed"),
    [("Last day of employment.", ["C4"]), ("Date the exit was notified.", [])],
)
def test_c4_parameters_sharing_a_type_need_distinct_descriptions(description, failed):
    document = _example(MODEL_ACTIONS)
    document["actions"][0]["parameters"].append({"name": "notice_date", "datatype": "Date", "description": description})
    assert _failed(_run(document)) == failed


def test_c4_projected_parameters_inherit_the_field_description():
    document = _example(MODEL_ACTIONS)
    parameters = document["actions"][0]["parameters"]
    parameters[0].pop("description")
    parameters.append({"name": "manager_id", "field": "EMPLOYEE.EMPLOYEE_ID"})
    assert _failed(_run(document)) == ["C4"]


# One case per remaining check.


def _ontology_actions() -> dict:
    return copy.deepcopy(_example(ONTOLOGY_ACTIONS))


def _model_actions() -> dict:
    return copy.deepcopy(_example(MODEL_ACTIONS))


def test_a1_reference_names_another_document():
    document = _model_actions()
    document["semantic_model_ref"]["name"] = "people_payroll"
    assert _failed(_run(document)) == ["A1"]


def test_a1_unresolved_host_skips_host_checks_with_a_warning():
    document = _model_actions()
    del document["semantic_model_ref"]["iri"]
    document["actions"][0]["affects"][0]["dataset"] = "NOT_A_DATASET"
    errors = _run(document)
    assert _failed(errors) == []
    assert any(isinstance(e, _VALIDATE.ValidationWarning) for e in errors)


@pytest.mark.parametrize("name", ["NotAnAction", "RecordEmployeeExit"])
def test_a3_bound_name_is_declared_once(name):
    document = _example(MCP_BINDING)
    document["actions"][1]["name"] = name
    assert _failed(_run(document)) == ["A3"]


def test_b1_action_names_are_unique():
    document = _ontology_actions()
    document["actions"].append(copy.deepcopy(document["actions"][1]))
    assert _failed(_run(document)) == ["B1"]


def test_b2_precondition_names_a_constraint():
    document = _ontology_actions()
    document["actions"][0]["preconditions"] = ["EmployeeIsActiv"]
    assert _failed(_run(document)) == ["B2"]


def test_b3_action_declares_no_target():
    document = _ontology_actions()
    document["actions"][0]["target"] = {"mcp": {"server": "https://hr.example.com/mcp", "tool": "t"}}
    assert _failed(_run(document)) == ["schema"]


@pytest.mark.parametrize(
    ("change", "failed"),
    [
        ({"concept": "Employe"}, ["C1"]),
        ({"concept": "ExitEvent"}, ["C2"]),
        ({"concept": "Any"}, ["C2"]),
        ({"concept": "EmployeeNumber"}, []),
    ],
)
def test_c1_c2_ontology_parameter_concepts(change, failed):
    document = _ontology_actions()
    document["actions"][0]["parameters"][0].update(change)
    assert _failed(_run(document)) == failed


@pytest.mark.parametrize(
    ("change", "failed"),
    [
        ({"field": "EMPLOYEE.EMPLOYEE_NR"}, ["C1"]),
        ({"field": "EMPLOYEES.EMPLOYEE_ID"}, ["C1"]),
        ({"field": "EMPLOYEE_ID"}, ["C1"]),
        ({"field": "EMPLOYEE.employee_id"}, []),
        ({"dataset": "EMPLOYEE", "field": "EMPLOYEE_ID"}, []),
        ({"datatype": "String"}, ["C3"]),
    ],
)
def test_c1_c3_projected_parameters(change, failed):
    document = _model_actions()
    document["actions"][0]["parameters"][0].update(change)
    assert _failed(_run(document)) == failed


def test_c2_datatype_cannot_name_a_dataset():
    document = _model_actions()
    document["actions"][0]["parameters"][1]["datatype"] = "EMPLOYEE"
    assert _failed(_run(document)) == ["schema"]


def test_c4_parameter_names_are_unique():
    document = _ontology_actions()
    document["actions"][0]["parameters"][2]["name"] = "exit_date"
    assert _failed(_run(document)) == ["C4"]


def test_c5_required_with_default():
    document = _ontology_actions()
    document["actions"][0]["parameters"][2].update(required=True, default=False)
    assert _failed(_run(document)) == ["C5"]


@pytest.mark.parametrize(
    ("entry", "failed"),
    [
        ({"concept": "ExitEvents", "operation": "create"}, ["D1"]),
        ({"concept": "ExitEvent", "operation": "modify", "relationships": ["employe"]}, ["D2"]),
        ({"concept": "ExitEvent", "operation": "modify", "relationships": ["employee"]}, []),
        ({"concept": "ExitEvent", "operation": "delete", "relationships": ["employee"]}, ["schema"]),
        ({"concept": "Employee", "operation": "modify"}, ["D4"]),
        ("ExitEvent", []),
    ],
)
def test_d_ontology_affects(entry, failed):
    document = _ontology_actions()
    document["actions"][0]["affects"].append(entry)
    assert _failed(_run(document)) == failed


@pytest.mark.parametrize(
    ("entry", "failed"),
    [
        ({"dataset": "EMPLOYEE_EXITS"}, ["D1"]),
        ({"dataset": "EMPLOYEE_EXIT", "fields": ["EXIT_DAY"]}, ["D2"]),
        ({"dataset": "EMPLOYEE_EXIT", "fields": ["exit_date"]}, []),
        ({"dataset": "EMPLOYEE_EXIT", "operation": "create"}, ["D4"]),
    ],
)
def test_d_model_affects(entry, failed):
    document = _model_actions()
    document["actions"][0]["affects"].append(entry)
    assert _failed(_run(document)) == failed


@pytest.mark.parametrize(
    ("reversibility", "failed"),
    [
        ({"kind": "undoable", "compensating_action": "ReinstateEmployee"}, ["schema"]),
        ({"kind": "compensating"}, ["schema"]),
        ({"kind": "irreversible", "compensating_action": "ReinstateEmployee"}, ["schema"]),
        ({"kind": "irreversible"}, []),
        ({"kind": "compensating", "compensating_action": "ReinstateEmployee", "window": "P30D"}, []),
        ({"kind": "compensating", "compensating_action": "ReinstateEmployee", "window": "PT36H"}, []),
        ({"kind": "compensating", "compensating_action": "ReinstateEmployee", "window": "30 days"}, ["E4"]),
        ({"kind": "compensating", "compensating_action": "ReinstateEmployee", "window": "P"}, ["E4"]),
    ],
)
def test_e_reversibility(reversibility, failed):
    document = _ontology_actions()
    document["actions"][0]["reversibility"] = reversibility
    assert _failed(_run(document)) == failed


_MCP = {"mcp": {"server": "https://hr.example.com/mcp", "tool": "t"}}


@pytest.mark.parametrize(
    ("target", "failed"),
    [
        ({**_MCP, "grpc": {"service": "s", "method": "m"}}, ["G1"]),
        ({}, ["schema"]),
        ({"nonportable_extensions": [{"vendor_name": "ACME", "data": {"callable": "x"}}]}, []),
        ({"mcp": {"server": "https://hr.example.com/mcp", "tool": ""}}, ["schema"]),
        ({"http": {"endpoint": "https://api.example.com/v1/exit", "method": "GET"}}, ["schema"]),
        ({"http": {"endpoint": "https://api.example.com/v1/exit", "method": "POST"}}, []),
        ({"http": {"endpoint": "https://bot:hunter2@api.example.com/v1/exit", "method": "POST"}}, ["G6"]),
        ({**_MCP, "security": {"scheme": "oauth2", "scopes": ["hr.write"]}}, []),
        ({**_MCP, "security": {"scheme": "api_key", "key": "s3cr3t"}}, ["schema"]),
    ],
)
def test_g_targets(target, failed):
    document = _example(MCP_BINDING)
    document["actions"][1]["target"] = target
    assert _failed(_run(document)) == failed


def test_g3_wire_names_are_unique():
    document = _example(MCP_BINDING)
    document["actions"][0]["target"]["mcp"]["parameter_map"]["exit_date"] = "regrettable"
    assert _failed(_run(document)) == ["G3"]


@pytest.mark.parametrize(
    ("statement", "failed"),
    [
        ("CALL people.reinstate_employee(@employee_id);", []),
        ("UPDATE people.employee SET status = 'ACTIVE' WHERE id = @employee_id", []),
        ("UPDATE people.employee SET note = 'a;b @x' WHERE id = @employee_id", []),
        ("SELECT * FROM people.employee WHERE id = @employee_id", ["G5"]),
        ("CALL a(@employee_id); CALL b(@employee_id)", ["G5"]),
        ("CALL people.reinstate_employee(@employee_id, @reason)", ["G5"]),
        ("   ", ["schema"]),
    ],
)
def test_g5_sql_statements(statement, failed):
    document = _example(SQL_BINDING)
    document["actions"][1]["target"]["sql"]["statements"] = [statement]
    assert _failed(_run(document)) == failed


def test_h1_constraint_names_are_unique():
    document = _ontology_actions()
    document["constraints"].append(dict(document["constraints"][0]))
    assert _failed(_run(document)) == ["H1"]


@pytest.mark.parametrize(
    ("change", "failed"),
    [
        ({"concepts": ["Employe"]}, ["H2"]),
        ({"expression": "Employee.state == 'ACTIVE'"}, ["H3"]),
        ({"expression": "Employee.status == 'Employee.state'"}, []),
        ({"expression": {"sql": "x"}}, ["schema"]),
        ({"description": ""}, ["schema"]),
        ({"external_ref": {"uri": ""}}, ["schema"]),
        ({"external_ref": "urn:acme:policy:hr:exit-approved"}, []),
    ],
)
def test_h_ontology_constraints(change, failed):
    document = _ontology_actions()
    document["constraints"][0].update(change)
    assert _failed(_run(document)) == failed


@pytest.mark.parametrize(
    ("change", "failed"),
    [
        ({"datasets": ["EMPLOYEES"]}, ["H2"]),
        pytest.param({"expression": {"sql": "EMPLOYEE.STATE = 'ACTIVE'"}}, ["H3"], marks=needs_sqlglot),
        pytest.param({"expression": {"sql": "EMPLOYEES.STATUS = 'ACTIVE'"}}, ["H3"], marks=needs_sqlglot),
        ({"expression": {"sql": "employee.status = 'ACTIVE'"}}, []),
        ({"expression": {"sql": " "}}, ["H3"]),
        ({"expression": "EMPLOYEE.STATUS = 'ACTIVE'"}, ["schema"]),
    ],
)
def test_h_model_constraints(change, failed):
    document = _model_actions()
    document["constraints"][0].update(change)
    assert _failed(_run(document)) == failed


def test_h3_without_sqlglot_warns(monkeypatch):
    monkeypatch.setattr(_VALIDATE, "SQLGLOT_AVAILABLE", False)
    errors = _run(_model_actions())
    assert _failed(errors) == []
    assert any("sqlglot is not installed" in e for e in errors)


def test_validate_file_reads_the_examples(capsys):
    actions = _schema("actions.json")
    binding = _schema("binding.json")
    assert _VALIDATE.validate_file(_EXAMPLES / ONTOLOGY_ACTIONS, actions)
    assert _VALIDATE.validate_file(_EXAMPLES / SQL_BINDING, binding)
    assert "Validation PASSED" in capsys.readouterr().out
