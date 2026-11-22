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

from importlib import resources

import duckdb
import pytest
from ossie_ost.expander import Catalog, expand


@pytest.fixture
def catalog():
    catalog = Catalog()
    catalog.add_model(
        "m",
        """version: 0.3.0.dev0
name: m
datasets:
  - name: dept
    source: scott.dept
  - name: departments
    source: scott.dept
    metrics: []
  - name: staff
    source: scott.emp
    primary_key: [empno]
    metrics:
      - name: sum_sal
        expression: {sql: SUM(sal)}
""",
    )
    catalog.add_view("dallas_depts", "select deptno from m.dept where loc = 'DALLAS'")
    return catalog


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("select count(*) from m.dept", [(4,)]),
        ("select d.deptno from m.dept as d where d.loc = 'DALLAS'", [(20,)]),
        ("select departments.deptno from m.departments where departments.loc = 'DALLAS'", [(20,)]),
        (
            "select agg(sum_sal) from m.staff where deptno in (select deptno from m.dept where loc = 'DALLAS')",
            [(10875,)],
        ),
        ("with d as (select * from m.dept) select count(*) from d", [(4,)]),
        ("select deptno from dallas_depts", [(20,)]),
        ("select count(*) from m.dept d join m.departments other on d.deptno = other.deptno", [(4,)]),
        (
            "select agg(s.sum_sal) from m.staff s join m.dept d on s.deptno = d.deptno where d.loc = 'DALLAS'",
            [(10875,)],
        ),
    ],
    ids=["standalone", "explicit-alias", "renamed-source", "in-subquery", "cte", "view", "dimension-join", "measure-join"],
)
def test_expand_datasets_without_metrics(catalog, sql, expected):
    # A dataset's source must be substituted even when it has no measures (#790).
    with duckdb.connect() as connection:
        connection.execute(resources.files("ossie_ost").joinpath("fixtures/scott.sql").read_text(encoding="utf-8"))
        assert connection.execute(expand(sql, catalog)).fetchall() == expected
