# C12 operator route tests

One test file must finish in under 10 seconds. When a file approaches the
budget, split it by area — never by test count — and share fixtures through
`operator_harness.py`, which holds no tests itself.

| File | Area |
| --- | --- |
| `test_c12_operator_identity.py` | operator identity, sessions, directory |
| `test_c12_operator_signup.py` | bootstrap signup, root doors, operator settings |
| `test_c12_operator_tenants.py` | tenant and user profile rows |
| `test_c12_operator_memberships.py` | users, memberships, grants |
| `test_c12_operator_applications.py` | application profiles, candidates, validation |
| `test_c12_operator_credentials.py` | credential intake, storage, revocation |
| `test_c12_operator_inventory.py` | inventory listing and failure paths |
| `test_c12_operator_repos.py` | repo capture, patches, scans, member reads |
| `test_c12_operator_datasources.py` | shared datasource definitions, verification |
| `test_c12_operator_datasource_sweep.py` | sweep handles, single-flight, polling, failure-keeps-verified |
| `test_c12_operator_catalog.py` | catalog scope, key-table ranking |
| `test_c12_operator_org_capture.py` | org capture runs, strikes, polling |
