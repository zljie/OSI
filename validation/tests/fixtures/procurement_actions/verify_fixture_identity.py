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

# Synthetic procurement fixtures. No real service access.
import hashlib, json, pathlib, yaml
root = pathlib.Path(__file__).resolve().parent
expected = {
 "procurement.ontology.actions.yaml": "e88e0056cee22b25b7888d7e2c5b545d8255220c63fe0976157de194b3e6f3c8",
 "procurement.ontology.binding.mock.yaml": "797149604e6dd42a9231f597eb12291959c5e2313e99c7d795c498da5fe5e3ce",
 "procurement.ontology.yaml": "dda367320e2e7b4ccf0ef8b1f0f273395db4298f549967df4ba257eef9e5e1af",
 "procurement.semantic.actions.yaml": "b7291f6ea67327e35eddcd37b6f1fc19e088b5a4f72a1955c4d5ff8cbb3d60b4",
 "procurement.semantic.binding.mock.yaml": "6c34956a4ebbd78cad619a47652fd937610b24aeeeeaae67112e921350b40bff",
 "procurement.semantic_model.yaml": "6aa61b8e295a2f51f92e974babc5c0378030ab3acf154569b3be532a87705c43",
}
for name, want in expected.items():
    value = yaml.safe_load((root/name).read_text())
    got = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    print(name, got)
    assert got == want, (name, got, want)
    rebuilt = root.parents[3] / 'examples' / 'procurement_action_case' / 'fixtures' / name
    value = yaml.safe_load(rebuilt.read_text())
    got = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    assert got == want, (str(rebuilt), got, want)
print("All six procurement documents match the local case's canonical JSON hashes")
