# Ontology and mapping resource governance — discussion candidate for #1187

Status: non-normative proposal and acceptance scenarios, not an implemented API.
Base: apache/ossie@f756246ede24a68e780c164a0bbe7af6b4b8633c, rest/openapi.yaml blob 646e55d8ee0e0ac2bda1f32bc8f78548d74fc0ad.
Related: apache/ossie#1187, #573, #1044, #458; see the discussion at https://github.com/apache/ossie/issues/1187#issuecomment-8021729133.

## Scope and existing decisions

The current beta REST contract exposes models, validation and discovery. It does not expose ontology or mapping CRUD. #1187 proposes adding those resources; capability names, endpoint paths, lifecycle, version transport and validation rules remain open. This note complements the existing proposal for atomic delete protection, distinguishable conflict types and permission-filtered references. It does not duplicate that proposal or presume acceptance, require an execution service, or require a new server-side history endpoint.

## A. Approval scope is distinct from resource revision

A client intending to remove a resource and its mappings should bind approval to an immutable identity (or a server-provided equivalent), the observed resource revision, and the exact affected mapping identities and revisions. A current resource revision alone cannot attest to the current dependency set: creating a mapping can change the set without replacing the ontology document.

If an implementation offers a compound mutation, authorization, the approved dependency set and current resource revisions must be rechecked together with the mutation at a single consistent transaction boundary. A mismatch must not silently expand approval or partially apply the approved mutations. If only individual CRUD operations are offered, the client must not describe a sequence of successful partial operations as an atomic approved deletion. Atomic multi-resource operations are an optional design, not a proposed mandatory endpoint here.

A conflict response should expose a stable machine-readable problem type rather than text matching. It must not reveal identifiers or counts that the caller is not entitled to observe. The server may return an opaque conflict indicator. An approval made using a partial dependency view cannot authorize invisible dependencies. Permission revocation after approval is a reason to stop, not permission to execute with old privileges.

## B. Historical calculation must not silently resolve to the current resource

A reproducible execution needs the exact versions or content digests of the ontology, mapping, semantic model, input snapshot and calculation/runtime configuration. The client may retain these artifacts; server-supported immutable history is another option. A replay must use the pinned artifacts or explicitly report unavailability. It must not silently substitute a resource with the same name, a new revision, or a new input snapshot. Reproduction requires the corresponding data and execution semantics, not merely an ETag.

Example (synthetic, not production data): 110 units × 8 − 625 = 255. A new published price of 9 yields 365. After current mapping references are removed and the current ontology is retired or deleted, a run pinned to the original artifacts still produces 255, or returns an explicit replay-unavailable outcome if necessary historical inputs cannot be retrieved. A same-name replacement cannot change the old result.

The current beta REST text says entity versions must not be reused for the same model name after deletion and recreation, uses Ossie-Entity-Version for optimistic concurrency, and treats ETags as cache validators only. Extending similar non-reuse semantics to ontology/mapping resources is a candidate for discussion. #1044 may alter transport. Do not assume a future transport or history API. In the current application protocol a stale entity version returns 409 and a missing required version 428; ordinary HTTP If-Match mismatch has different semantics (412).

## Acceptance vectors (candidate; no current Ossie server is claimed to implement them)

| ID | Initial / mutation | Expected observation |
| --- | --- | --- |
| G1 | Approve O-A rev7 with M1 rev3; add M2 while O-A stays rev7 | scope changed; no unbind/delete receipt; new approval required |
| G2 | Replace O-A rev7 with rev8 | revision conflict; no mutation |
| G3 | Delete O-A, create same name O-B with apparent rev7 | old identity does not authorize O-B |
| G4 | Replace M1 rev3 with rev4 | prior approved mapping revision is stale; no mutation |
| G5 | A hidden M2 is added | reject compound delete; do not disclose M2 or protected count |
| G6 | Client checks, then M2 is bound before server writes | authoritative atomic recheck rejects; M1 and M2 remain |
| G7 | Revoke permission after approval | reject without write receipt |
| G8 | Identity, revisions, dependencies, permissions unchanged | explicitly supported atomic operation succeeds; verify no dangling references |
| G9 | Sequentially commit unbind M1 then fail delete due to M2 | do not report full or atomic success; report partial outcome |
| R1 | Historical run A pins original resources and price 8 | 255 |
| R2 | Publish price 9 and execute a new run B | 365; run A remains 255 |
| R3 | Remove current references, retire/delete current resource, recreate same name | replay A yields 255 from pinned evidence or explicit unavailability, never silently 365 |
| R4 | Pinned artifact missing or hash mismatched | explicit unavailable/integrity failure; no substitute |
| E1 | Distinguish stale version from in-use dependency conflict under current 409 protocol | stable distinct problem types and recovery actions; no reliance on detail text |
| E2 | Missing required version | 428 under current application protocol; do not conflate with HTTP If-Match 412 |

These vectors are derived from independent local FastAPI/SQLite experiments and negative controls, not an upstream API integration test. A future conformance suite should exercise an actual implementation of the accepted OpenAPI contract, with isolation and authorization, verify post-state/receipts, and retain raw request/response evidence. No real enterprise data or write operation is required.
