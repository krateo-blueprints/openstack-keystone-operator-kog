---
type: Log
title: openstack-keystone-operator-kog — log
description: Curated chronological history of the openstack-keystone-operator-kog blueprint — notable changes and decisions, not a generated changelog.
resource: oci://ghcr.io/krateo-blueprints/charts/openstack-keystone-operator-kog
tags: [krateo, kog, keystone, log, history]
timestamp: 2026-11-18T00:00:00Z
---

# Log

Curated history; release notes live in GitHub Releases.


## 2026-12-19 — an application credential secret can now be supplied, instead of being lost

Keystone returns a generated application credential secret **only in the create response**. This
chart persists no vendor response body, and `GET` does not return it again, so a credential created
without a caller-supplied secret was live and unusable: nothing anywhere held the value. The id and
project id were in `additionalStatusFields`; the secret was in neither status nor any Secret.

`spec.application_credential.secret_ref` now sources that field from a Kubernetes Secret in the
resource's own namespace, through oasgen-provider's `secretRef` resolver (available since 0.58.0,
verified against the published `types.go` at that tag with 0.12.0 as a negative control, so the
chart's existing `>= 0.58.0` floor already covers it). The pointer is stripped from the request
body before it is sent, so Keystone never receives it.

The plaintext `spec.application_credential.secret` is unchanged and still works — measured, not
assumed: a nested `inBody` field is not suppressed from the generated spec whether the resolver is
conditional or not. The generator's own comment describes suppression for resolver-supplied
*parameters*; running the body case through `BuildSpecSchema` with an unconditional arm as the
discriminator showed no suppression in any arm. So this is additive for every existing resource.

What it does not do: it cannot capture a secret Keystone already generated. `secretRef` is
request-direction — it supplies a value, it cannot store one. Application credentials are immutable
here (no `update` verb), so a credential created without `secret_ref` has to be deleted and
recreated.

`hack/check-resolver-shape.py` screens every RestDefinition resolver in the chart for the three
shapes that fail silently: a pointer aliased onto its own destination (stripped immediately after
being written), a `when` guard reading a different path than the resolver (false while the pointer
exists, skipping the mapping with no error), and a pointer stripped out of a container the vendor
echoes back (non-converging drift). The first two fail the build; the third warns, because deciding
it needs the vendor's response schema, which the screen does not resolve. Its self-test runs before
the sweep and uses historical bad states as positive controls, and a sweep that screens no resolver
reports VOID rather than PASS.


## 2026-12-16 — deleting an IdentityDomain never disables it first

Keystone refuses to delete an enabled domain. This chart's `delete` issues `DELETE
/v3/domains/{id}` without disabling it, is answered `403`, and retries while holding the finalizer,
so the CR never goes away and the domain stays at Keystone. Measured against a live Keystone: 11
attempts in 182 s, body `Cannot delete a domain that is enabled, please disable it first.` A domain
is enabled unless stated otherwise, so this affects any domain this chart created — every tenant
teardown, not an edge case.

The cause is the vendor rule, not a token scope: the quoted body names it. `DomainSpec` has always
exposed `enabled`, and its own description states the rule, so the constraint was documented in the
schema and nothing acts on it.

The two-step route through the CR is verified working: patch `spec.domain.enabled: false`, wait for
it to be applied, then delete — one `DELETE`, `204`, finalizer released, about five seconds. That is
now documented in the README as the supported route.

A real fix needs teardown to express "disable, then delete" as an ordered pair. A RestDefinition
cannot declare that today; delegating `delete` to a Snowplow RESTAction via `deleteApiRef` is the
only existing escape and does not work from a chart-only install (oasgen-provider #262, open).

## 2026-11-28 — values.schema.json default for IdentityGroup matches values.yaml

`restdefinitions.group.enabled` had `default: false` in `values.schema.json` and `true` in `values.yaml`.
core-provider generates a Composition's CRD from the schema, so a Composition got `false` while
`helm install` got `true`. The schema now says `true` (PUBLISHING.md rule 15). Existing Compositions keep
their stored value until edited; a new Composition now gets the IdentityGroup RestDefinition.
The README, `docs/usage.md`, `docs/overview.md`, `docs/configuration.md`, `docs/llms.txt` and the
federation sample still described IdentityGroup as disabled or
crdgen-blocked, which values.yaml stopped saying in 0.3.0; they now match.

## 2026-11-18 — create reachability rests on evidence, not on a declared 404

The nova KOG pointed out, and I confirmed at oasgen-provider 0.80.0, that rest-dynamic-controller
decides absence from the **wire** status (`validators.go:148-150`). A 404 declared in the OAS is
documentation only. Nova shows why that matters: its quota GET answers 200 for any project and its
keypair GET 404s, yet neither declares a 404. So the create-reachability report:
- passes automatically only on declarations the controller acts on: `notFoundBody` and
  `notFoundCodes` (consuming file:line in `hack/README.md`);
- otherwise needs `kog.openstack.krateo.io/get-absent-evidence` with the vendor citation. Without
  it the report prints a WARNING that this cannot be decided statically, and an empty value is
  refused;
- warns separately about a get that tolerates 404, which masks a deletion.

The five keystone candidates (role assignment, group role assignment, identity provider, mapping,
protocol) now carry the evidence: Keystone source file:line, plus the live measurement for the role
assignment. The OAS 404s stay as documentation. A summary line always reports what was checked, even
for a chart with no findby at all. The inert findby + get + create verdict uses the same
rule. A declared OAS 404 alone leaves that shape inert, while an evidence annotation makes it a plain
unreachable findby.

## 2026-11-18 — findby gate: the oasgen version it assumes; the inert findby+create shape

The reachability verdicts hold only from oasgen-provider 0.52.0 (#421, which fixed #419). Before it, a
self-referencing path parameter had no spec field, so the get was not spec-buildable and a findby on
the same kind was live. The ironic KOG measured the routing identically at 0.61.0 and 0.80.0.
- The gate names that assumption (`SPEC_BY_NAME_MIN`), reads the repository's minimum from the README
  ("oasgen-provider >= X.Y.Z", now stated: 0.58.0, the lookups' floor), and refuses a missing,
  ambiguous or too-low declaration. Its messages say which version they hold at.
- A stale action-only exemption is reported with that version coordinate. An exemption that looks
  stale is often a correct reading whose version moved.
- A findby + spec-buildable get + create kind whose get declares no absence (the ironic NodePower
  shape) has its own verdict: findby AND create are inert, and the kind works only through get +
  update. That is a WARNING with an update verb and a failure without one.

## 2026-11-18 — findby gate: reachability (an unreachable findby, a create that may not run)

rest-dynamic-controller fills a call's path parameters from spec fields by name before it applies any
request mapping (0.80.0 `builder.go` `BuildCallConfig`: spec at L179, mappings at L192-193). So a get
whose path parameters all come from required spec fields is used from the first reconcile. The ironic
KOG pinned this behaviour at oasgen 0.59.0 and later. Two new checks in
`hack/validate-findby-identifiers.py` follow from it:
- **A findby on such a kind is refused as unreachable.** It is reported as a reachability problem,
  not an identifier problem.
- **Its create runs only when that get reports absence.** The gate prints every such kind. It is fine
  when the get declares a discriminator, a `notFoundBody` or a 404 response; otherwise it prints a
  WARNING, not a failure. The create's path does not settle it: nova's quota GET answers 200 for any
  project.

The Keystone federation GETs (identity provider, mapping, protocol) now declare the 404 Keystone
returns when the object is absent (`exception.*NotFound`). All five keystone kinds that meet the
precondition print "fine". Also removed: two `hack/__pycache__/*.pyc` files committed by mistake (one
in #25), and `__pycache__/` is now ignored.

## 2026-11-18 — findby gate: per-verb policy, both mapping lists, declared action-only kinds

`hack/validate-findby-identifiers.py` now models three things it ignored. All three came from the
ironic KOG, whose gate had already met each one:
- `identifiersMatchPolicy` is read from the findby verb, and OR is the default. Under OR one matchable
  identifier is enough; under AND every identifier must be matchable. A policy written at resource
  level is refused, because it would silently fall back to OR.
- An identifier must also exist in the CR spec oasgen-provider generates (the request body plus the
  parameters no request mapping supplies). Request mappings are read from both `requestFieldMapping`
  and `fieldMapping`, which oasgen-provider merges at load.
- A kind whose findby must never match (the create is the action) can declare that with the
  annotation `kog.openstack.krateo.io/findby-action-only: <reason>`. The exemption is accepted only on
  a create-only kind whose findby really cannot match. An undeclared never-matching findby, or a stale
  exemption, is refused.

The self-test grew from 3 to 15 detector cases.

## 2026-11-18 — 0.4.2: IdentityRoleAssignment becomes Ready

Measured on live data-plane run dp303 (GKE, blueprint 0.3.73, keystone-kog 0.4.1,
rest-dynamic-controller 0.80.0): an `IdentityRoleAssignment` stayed Ready=False while Synced=True.
The controller logged `PUT …/roles/{r}` → 204, then `GET /role_assignments` with absence inferred
again for the same generation, and sent the PUT again, forever.

The kind was observed with `findby GET /role_assignments` on the identifiers `project_id`, `user_id`,
`role_id`. Keystone lists each assignment nested, as `user.id`, `role.id` and `scope.project.id`
(`keystone/api/role_assignments.py` `_format_entity`), so those keys were never present and the match
could never succeed. The OAS item schema was `additionalProperties: true`, so nothing showed it.

It now uses Keystone's check endpoint, `GET /projects/{project_id}/users/{user_id}/roles/{role_id}`
(204 granted, 404 not), like `IdentityGroupRoleAssignment`. The identifiers are unchanged because
they are immutable on an installed RestDefinition, and with no findby they are compared against
nothing. A new CI gate, `hack/validate-findby-identifiers.py`, refuses any findby whose identifiers
are not keys of its declared list item, and any findby item that declares no properties.

## 2026-11-13 — 0.4.1: the auth-bridge survives a password rotation

Measured by the OpenStack blueprint on GKE: after its upgrade rotated the Keystone admin password, the
auth-bridge kept the password it read at start (`envFrom`) and called Keystone with it every ~10 s
(316 failed `POST /v3/auth/tokens`), which locked the admin account for every client for 30 minutes.
Its readiness probe proxied `GET /` to Keystone, so the 401 made the pod unready, the Service lost its
endpoints, and every controller saw "connection refused" instead of an identity error.

The credentials Secret (openrc or clouds.yaml) is now mounted and re-read: a changed Secret rebuilds
the session with no restart. Rejected credentials get one attempt, then 503 with the reason and no
call to Keystone until they change or `authBridge.credentialRetrySeconds` (default 300) passes.
Readiness is `/_bridge/ready`, served by the proxy itself; `/_bridge/auth` reports the auth state.
The Deployment rolls when the proxy script changes (`checksum/script`). Gated in CI by
`hack/test-auth-bridge.py`: the real script in front of a fake Keystone (14 assertions). The same
scenario against the 0.4.0 script sent 11 failed authentications for 11 requests and answered 502.

## 2026-11-12 — 0.4.0: domains by name for identity providers and projects

`IdentityFederationProvider` accepts `spec.identity_provider.domain` and `IdentityProject` accepts
`spec.project.domain`: a domain NAME, resolved to its id at create by a lookup (`GET /domains?name=`),
the way `IdentityGroup` already resolves its domain. A domain created by an `IdentityDomain` gets a
server-generated id, so before this its id had to be copied into these resources by hand. An explicit
`domain_id` still wins and skips the lookup; `domain` is never sent to Keystone. Both are additive: existing
CRs are unchanged. The two RestDefinitions also move from the deprecated `requestFieldMapping` to
`fieldMapping` (same behaviour).

Measured on GKE (Keystone 2026.1 from the OpenStack blueprint 0.3.47, oasgen-provider 0.60.0): an
`IdentityFederationProvider` with `domain: keycloak` was created with the `keycloak` domain's id as its
`domain_id`, and `IdentityProject`s with `domain: keycloak` were created in that domain (rendered by
krateo-openstack-federation).

## 2026-11-12 — 0.3.2: appVersion corrected to 2026.1

No chart change. 0.3.1 set `appVersion` to `2025.1`, which is wrong: the validation ran the OpenStack
blueprint 0.3.47's default `keystone_api` image, `quay.io/airshipit/keystone:2026.1-ubuntu_noble`.
`2025.1` is the tag of the separate OIDC-enabled image (`keystone-oidc`), which that run did not use.

## 2026-11-12 — 0.3.1: listed on the Marketplace

No chart change. The repo now uses the org's canonical release workflow: a tag is refused unless
the tagged commit passed `lint.yaml` (which now also runs on every push to `main`), and the chart
goes to the Marketplace blueprints index as well as GHCR, with the stamped CompositionDefinition
inside the archive. 0.3.0 was published to GHCR only. `appVersion` is now the Keystone release the
chart is validated against (`2025.1`); it had been left at `0.2.0`. See [release](release.md).

## 2026-11-12 — 0.3.0: groups and group role assignments; credentials from the blueprint

`IdentityGroup` is on by default, modelled flat with the envelope handled by request/response
transforms (the envelope property had broken crdgen), its domain addressed by name.
`IdentityGroupRoleAssignment` is new and on by default: a role granted to a group on a project, by
names. Both need oasgen-provider >= 0.58.0. `authBridge.openrcSecret` lets the auth proxy use the
OpenStack blueprint's own admin Secret. Validated end to end against a real Keystone on GKE (see
[api](api.md)).

The schema no longer `required`s `authBridge` or `authBridge.upstreamEndpoint`. Both have
defaults (an empty endpoint means auto-discovery), and core-provider makes a `required` key
mandatory on the Composition CR before those defaults apply, so a Composition that omitted them
was rejected. CI now gates this with `hack/check-schema-required.py`.

## 0.2.0

- OS-FEDERATION resources added: `IdentityFederationProvider`, `IdentityMapping`,
  `IdentityFederationProtocol`. Federation trust (external OIDC IdP → Keystone → Horizon)
  is now declared as CRs and was validated live end-to-end (GitHub → Keycloak → Keystone).
- Federation gotchas encoded in `chart/samples/federation.yaml`: `update` maps to `PATCH`
  (Keystone `PUT` is create-only, 409 on existing); no `domain` in the mapping's `projects`
  local rule; pin the IdP `domain_id`; clean up stale shadow users on IdP recreate.

## 0.1.0 (initial)

- KOG packaging of Keystone identity v3: `IdentityProject`, `IdentityUser`, `IdentityRole`,
  `IdentityDomain`, `IdentityRoleAssignment` validated end-to-end (real objects created,
  role grant `PUT → 204`).
- Auth-bridge introduced: an openstacksdk reverse proxy that injects a fresh `X-Auth-Token`
  on every call (auto-refreshing, in-cluster), so the plain-HTTP controller can reach
  Keystone without token exchange.
- `Identity*` Kind prefix adopted to avoid the crdgen Kind-vs-envelope-property collision.
- `IdentityGroup` shipped disabled — crdgen emits an undefined Go type `Group` for the
  `group` envelope property (`unknown type Group`); pending an upstream crdgen fix.
- `IdentityApplicationCredential` shipped disabled — create leaks the path-only `user_id`
  into the body (Keystone 400); `get`/`delete` work. Needs a KOG exclude-from-body mapping.
