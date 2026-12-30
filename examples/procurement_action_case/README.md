# Procurement Action case: two hosts, one review workflow

This is a synthetic, local consumer demonstration for the proposed Actions document
and binding profile in [apache/ossie#871](https://github.com/apache/ossie/pull/871).
It does not call MCP or a procurement service. The consumer writes only to in-memory
Python dictionaries. Its governance, operation reference and retry envelope are local
demonstration contracts, not new Ossie schema fields.

## Fixed sources and status

- Official host schemas: Core `753db348f3f1c574433d031fc0b70d32e020066b`.
- Procurement source: PR #876 `a41a7f859104b7feb3921ba9ceab288c827eb287`.
- Proposed Actions text: `1cb756f3e77a754121fb3d966cab7af2d7d91552`.
- Author's candidate schemas and validator: `c6a620301f6709f79408bb854b76dea28795e358`.
- Candidate adaptation before this integration: `c78c60efedf57c9fe8b2ea1f54baf20b66774633`.

Core #850 is merged: declarations use `concepts` and `name`; roles, Action parameters,
affected concepts and mappings still refer to concepts with `concept`. On 2026-12-14,
#871 was ready for review but unmerged. Its author stated the discussion ends on
2026-12-15 at 20:00 UTC and the work targets a release after 0.3.0. Neither the author's
candidate nor this fork integration is a formal Actions standard.

`source_manifest.json` records exact source identities. The six generated host,
Actions and binding documents preserve the canonical JSON hashes of the previously
reviewed six-document fixture. This complete package restores the consumer, fixture
builder and target-contract checks alongside those documents, and independently
validates them against the current fixed Core.

## Business effect

The synthetic B line belongs to supplier V01. It is confirmed, with 50 units ordered
and 55 accepted. The illustrative predicate is `accepted > ordered * 1.05`, so B
qualifies: 55 is greater than 52.5. Five percent is an example, not an established
business rule.

`RequestOverReceiptReview` creates a `pending` review record linked to B, recording a
reason and a service-assigned request identifier. It does not approve the excess,
change accepted or ordered quantities, or clear the derived `needs_review` flag.
`WithdrawOverReceiptReview` changes the review status to `withdrawn` while preserving
the original record and audit. Only the original requester can withdraw a pending
review in this local policy. Approval and rejection by an approver are not implemented.

| Contract | Semantic model host | Ontology host |
|---|---|---|
| Host | `semantic_model_ref` | `ontology_ref` |
| Request target | `line_id`, projected from `order_lines.line_id` | `order_line`, concept `PurchaseOrderLine` |
| Request wire name | `purchase_order_line_id` | `purchase_order_line_id` |
| Created object | dataset `review_requests` | concept `OverReceiptReviewRequest` |
| Withdraw target | `request_id` | `review_request` |
| Withdraw wire name | `review_request_id` | `review_request_id` |
| Rule expression | core Expression Object | ontology expression string |

Direct calls have separate operation identities over shared business data. A second
host cannot borrow the first host's receipt. If a pending review already exists for
the line, a new request reaches the business guard and is rejected.

## Replay a receiving event through either host

The separate SQLite probe accepts the same `OverReceiptDetected` event through
`/events/semantic` and `/events/ontology`. Both map the subject to the same review
request in this example. After checking the source, caller's current supplier scope
and line revision, the probe locates the original host by caller, source and event ID
inside the write transaction. It checks the full event and operation fingerprint
before using that host for read-back. Direct calls and `/outcomes/{host}` stay
host-specific, even when a manual key looks like an event key.

For line B, either delivery order returns the same request ID with one pending
review, one logical `OverReceiptReviewRequested` and unchanged quantities of 50
ordered and 55 accepted. A different event ID must pass the ordinary business
guard. Conflicting content or ambiguous event history fails with
`IDEMPOTENCY_CONFLICT`. Responses marked `accepted` or `unknown` include
`origin_host` and `key` for a subsequent outcome check. Publication waits for
confirmed read-back. Transport retries can still deliver the same outbox ID again.

Run the probe and the optional in-process HTTP tests from this directory. The
probe uses the standard library. The HTTP tests also require FastAPI and HTTPX.
Both use temporary local databases, simulated authority and no external broker.

```sh
python service_event_probe.py -v
python service_event_http_test.py -v
```

## Reproduce the standalone local case

Use Python 3.11 or later, with the dependencies in `requirements.txt`:

```sh
python -m pip install -r requirements.txt
python build_fixtures.py
python check_contract.py
python -m unittest discover -p 'test_*.py' -v
python simulator.py
```

The builder is offline and uses bundled, fixed sources. It does not take schemas from
an adjacent working directory. The local suite has 79 test methods in this revision;
several methods exercise both hosts or multiple negative cases. Do not add that
number to the older 54/63/81 reports as though all were new or disjoint tests.

For the full candidate validator, use this fork checkout at the exact delivered
commit and the existing `action-candidate-verification.yml` workflow. It runs the
official host checks, integrated validator suite, the author's 86 Actions tests,
both host documents, both Actions documents and both binding profiles. It also
compares generated fixtures with the independently pinned original document hashes,
then runs the local contract and consumer checks. The author's 86 tests are part of
the full validator pytest suite and are not additional distinct coverage.

## What the local checks prove

- Successful request and withdrawal preserve the original procurement quantities.
- Exactly 5% over receipt is rejected by the strict sample predicate; the next
  integer unit above that boundary is accepted in the sample.
- Missing or ambiguous targets, wrong role or supplier, stale business revision,
  unavailable rule evaluation, invalid input and non-pending withdrawal fail before
  a write.
- Eight concurrent identical submissions cause one write and one audit record per
  host in a single process.
- Identical operation/key/payload replays the saved result. Changed payload is
  rejected. Changed definition under the same stable namespace is rejected rather
  than opening a new idempotency namespace.
- A definition revision binds the Actions document, host document, binding profile,
  target schema, local consumer version and governance contract. The original
  operation reference is required to retrieve an unknown outcome after a definition
  changes. Response loss never authorizes a blind retry.
- Mutating a returned object cannot alter a stored receipt. Cached replay still
  rechecks the current caller's supplier scope.
- Target compatibility detects type mismatches, mapped names forbidden by a closed
  schema and required target inputs with no Action parameter. An unavailable,
  invalid or unsupported target schema is explicitly reported by local checks.
  Optional or defaulted logical parameters are explicitly unsupported by both this
  checker and the fixture consumer; it does not inject defaults. Referenced,
  composed or untyped target properties are reported as unsupported rather than
  accepted as compatible.

The author candidate excludes G4 because it has no target schema. The added checks
here use the bundled mock input schema. `LOCAL_*` diagnostic codes are local
demonstration requirements, not newly invented Appendix A rules. This is a limited
checker for the supplied scalar parameters and object input schemas, not a solver
for arbitrary JSON Schema or a general ontology expression evaluator.

## Execution limits

In `simulator.py` the lock and idempotency store are in-memory and last one process only. There is no
durable retention, multi-process atomicity, authenticated network caller, production
transaction, real MCP transport or real procurement state read-back. The target URL
under `example.com` is a placeholder. Governance and security metadata are not
authorization. The mock envelope is trusted test context, not a proposed production
authentication API. M4 real-service acceptance remains open until both hosts use an
authorized test interface and verify its actual state, errors, retries and audit.

See `BUSINESS_PREPARATION.md` for the small set of business and system inputs needed
to replace this demonstration with a real interface test. Formal spec acceptance,
local engineering acceptance and real-service acceptance are separate milestones.
