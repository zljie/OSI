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

"""Regression vectors for pre-existing qualified identifiers (#803 candidate).

These test syntax compatibility only, not SQL three-valued semantics or native
RelationalAI execution.
"""

import pytest

from ossie.ontology.expr.formula.model import DatasetFieldHandle, DatasetRefHandle, DotJoinHandle, WhereExpr
from ossie.ontology.expr.formula.parser import FormulaParser
from ossie.ontology.model import Dataset, DatasetField, OntologyComponent, SemanticModel


KEYWORDS = ("CASE", "ELSE", "END", "IS", "NULL", "THEN", "WHEN")


def _parser():
    sm = SemanticModel(name="keyword_compatibility")
    sm.add_dataset(Dataset(name="K", source="K", fields=[
        DatasetField(name=k, expression=k) for k in (*KEYWORDS, "ordinary")
    ]))
    for k in KEYWORDS:
        sm.add_dataset(Dataset(name=k, source=k, fields=[DatasetField(name="v", expression="v")]))
    return FormulaParser(OntologyComponent(), sm)


def _reference(node, dataset, field):
    assert isinstance(node, DotJoinHandle)
    assert isinstance(node._handle1, DatasetRefHandle)
    assert node._handle1.name() == dataset
    assert isinstance(node._handle2, DatasetFieldHandle)
    assert node._handle2._field.name == field


@pytest.mark.parametrize("keyword", KEYWORDS)
@pytest.mark.parametrize("separator", [".", " . "])
@pytest.mark.parametrize("position", ["dataset", "field"])
def test_legacy_qualified_names(keyword, separator, position):
    dataset, field = (keyword, "v") if position == "dataset" else ("K", keyword)
    node = _parser().parse_formula(dataset + separator + field)
    _reference(node, dataset, field)


@pytest.mark.parametrize("expression, field", [
    ("CASE WHEN K.CASE = 1 THEN K.END END", "END"),
    ("CASE WHEN K.END = 1 THEN K.CASE ELSE NULL END", "CASE"),
    ("CASE WHEN CASE.v = 1 THEN K.END END", "END"),
    ("CASE WHEN K.CASE = 1 THEN K.WHEN END", "WHEN"),
])
def test_sql_with_existing_identifiers(expression, field):
    node = _parser().parse_formula(expression)
    assert isinstance(node, WhereExpr)
    _reference(node.expr(), "K", field)


@pytest.mark.parametrize("expression", [
    "K.missing",
    "CASE WHEN K.CASE = 1 THEN K.END ELSE 0 END",
    "CASE WHEN K.CASE = 1 THEN K.END WHEN K.CASE = 2 THEN K.END END",
])
def test_invalid_or_unsupported_forms(expression):
    with pytest.raises((ValueError, SyntaxError)):
        _parser().parse_formula(expression)
