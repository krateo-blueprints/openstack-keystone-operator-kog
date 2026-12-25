<p align="center">
  <img src="docs/krateo-loves-keystone.png" alt="Krateo loves OpenStack Keystone" width="900"/>
</p>

# openstack-keystone-operator-kog

A Krateo Operator Generator (KOG) blueprint that turns **OpenStack Keystone (identity
v3)** resources into native Kubernetes custom resources.

## What is this

There is no hand-written controller: a hand-curated OpenAPI subset per resource plus
Krateo's generic [`oasgen-provider`](https://github.com/krateo-platformops/oasgen-provider)
and [`rest-dynamic-controller`](https://github.com/krateo-platformops/rest-dynamic-controller)
reconcile each CR into a real Keystone object. `kubectl apply` an `IdentityProject` /
`IdentityUser` / `IdentityRole` / … and it becomes a Keystone object.

Because the controller speaks plain HTTP and cannot do Keystone token exchange, the chart
ships an **auth-bridge**: an openstacksdk reverse proxy that authenticates with an admin
`clouds.yaml` and injects a **fresh** `X-Auth-Token` on every call (auto-refreshing,
in-cluster). The resource set spans projects, users, roles, domains, role assignments, and
the OS-FEDERATION trust (external OIDC/SAML IdP → Keystone), with `IdentityGroup` and
`IdentityApplicationCredential` shipped disabled behind documented crdgen/body-leak
caveats.

`IdentityProject` carries Keystone's native project tags (`spec.project.tags`, `key=value` strings,
drift on them, including a tag added out of band, is restored). See [docs/api.md](docs/api.md#identityproject-tags-044).

Full picture: [docs/index.md](docs/index.md) and [docs/overview.md](docs/overview.md).

## Install

Requires **oasgen-provider >= 0.58.0**: `IdentityGroup` and `IdentityGroupRoleAssignment` need path and
query parameters supplied by lookups ([docs/api.md](docs/api.md)). CI reads this minimum
(`hack/validate-findby-identifiers.py`), so keep it the one place the version is stated.

Prereq — Krateo's KOG provider and a `clouds.yaml` Secret:

```bash
helm repo add krateo https://charts.krateo.io && helm repo update
helm upgrade --install oasgen-provider krateo/oasgen-provider -n krateo-system --create-namespace
kubectl -n krateo-system create secret generic keystone-clouds --from-file=clouds.yaml=clouds.yaml
```

Then either as a Helm chart:

```bash
helm upgrade --install keystone-kog ./chart -n krateo-system \
  --set authBridge.osInterface=internal \
  --set authBridge.upstreamEndpoint=http://keystone-api.openstack.svc.cluster.local:5000/v3
```

…or as a Krateo Composition:

```bash
kubectl apply -f compositiondefinition.yaml
kubectl apply -f examples/composition/composition.yaml
```

Details and the `clouds.yaml` shape: [docs/usage.md](docs/usage.md).

## Configure

Everything is `chart/values.yaml`, typed by `chart/values.schema.json`. Most used:

| Setting | Default | Effect |
|---|---|---|
| `authBridge.upstreamEndpoint` | `""` | The in-cluster Keystone identity endpoint (the key user input). |
| `authBridge.cloudsSecret` | `keystone-clouds` | Secret holding `clouds.yaml` (created out-of-band). |
| `restdefinitions.<res>.enabled` | per-resource | Toggle which `Identity*` CRDs are emitted. |

`IdentityApplicationCredential` is off by default (`IdentityGroup` is on); `IdentityDomain`
must be disabled before it can be deleted. Full surface:
[docs/configuration.md](docs/configuration.md).

## Application credential secrets: supply one, or it is unrecoverable

`IdentityApplicationCredential` sends a secret that Keystone returns **only in the create
response**. This chart does not persist a vendor response body anywhere -- `additionalStatusFields`
carries the id and the project id, never the secret -- and `GET` does not return it again. So when
the caller supplies nothing, Keystone generates a secret that **nobody can read afterwards**: the
credential exists and is unusable.

Supply one from a Secret you already own:

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: my-app-cred            # same namespace as the Custom Resource
stringData:
  secret: <the application credential secret>
---
apiVersion: identity.krateo.io/v1alpha1
kind: IdentityApplicationCredential
metadata:
  name: ci-runner
spec:
  user_id: <owning user id>
  application_credential:
    name: ci-runner
    secret_ref:
      name: my-app-cred
      key: secret
```

The pointer is removed from the request body before it is sent, so Keystone never receives
`secret_ref` itself. The Secret is always read from the Custom Resource's own namespace: there is
no field naming another one, by design in oasgen-provider rather than by convention here.

Both members of `secret_ref` are required together. The resolver's guard reads `name` alone, so a
resource carrying only `key` would pass admission, fail the guard, and create a credential with a
Keystone-generated secret -- silently, because nothing errors on that path. Requiring both makes
that state unrepresentable.

`spec.application_credential.secret` still exists and still works, so nothing that sets it today
breaks. It stores the value in plaintext in the Custom Resource, readable by anyone who can `get`
the resource, which is why `secret_ref` is the documented path. If both are set, `secret_ref` wins.

**What this does not do.** It does not capture a secret Keystone generated -- `secretRef` is a
request-direction resolver, so it supplies a value, it cannot store one. A credential already
created without `secret_ref` cannot be recovered by setting it afterwards: application credentials
are immutable (this kind has no `update` verb), so the field is read on create and never again.
Delete the resource and create a new one.

## Known limitation: deleting an `IdentityDomain` does not disable it first

**Keystone refuses to delete a domain that is still enabled**, and this chart's `delete` issues
`DELETE /v3/domains/{id}` without disabling it first. Keystone answers `403` and the controller
retries indefinitely while the finalizer is held, so the CR never goes away and the domain stays at
Keystone.

Measured against a live Keystone: 11 `DELETE` attempts in 182 s, every one refused, with this body:

```json
{"error":{"code":403,"message":"Cannot delete a domain that is enabled, please disable it first.","title":"Forbidden"}}
```

A domain is enabled unless you say otherwise, so this affects **any** domain created from this
chart — it is not an edge case and it blocks tenant teardown.

### Workaround: disable through the CR, then delete

Verified against a live Keystone: setting the field reaches Keystone, and the delete then succeeds
with a single request and releases the finalizer in about five seconds.

```bash
kubectl patch identitydomain <name> --type merge -p '{"spec":{"domain":{"enabled":false}}}'
# wait for the update to be applied -- enabled:false must be readable back from Keystone
kubectl delete identitydomain <name>
```

Do not skip the wait: the delete has to find the domain already disabled, so issuing both at once
can still hit the 403.

`DomainSpec` has carried `enabled` from the start, and its own description states the rule
(*"Domains must be disabled (enabled:false) before they can be deleted"*) — the constraint was known
when the schema was written and nothing acts on it.

**A one-step fix can be declared, and it is not implemented here.** oasgen-provider's `deleteApiRef`
(present at 1.11.0, 1.15.0 and 1.16.0) hands the delete to a Snowplow RESTAction, which can disable
the domain and then delete it while the finalizer is held. An earlier revision of this section said
a RestDefinition "cannot declare" that; it can. What it cannot do is work on a default install:
delegation needs the **oasgen-provider** install (not this chart) configured with
`rdc.env.URL_SNOWPLOW`, `rdc.env.URL_AUTHN` and a projected `serviceAccountToken` with audience
`authn`. That chart ships `rdc.env: {}`, and on such an install a delegated delete wedges with *"no
snowplow client is configured"* (oasgen-provider #262 and installer #578, both open). So until a
delegated delete ships as an opt-in, the two steps above are the supported route.

## Clearing the create-pending annotation on a POST-created kind

If a resource latches with a `PendingReferent` create-decline (oasgen-provider #1302), removing
`krateo.io/external-create-not-requested` releases it. **Measured, on both the published build and
the #1298 build:** the latch released in 21 s and 20 s, the controller logged `Recovered from
incomplete external create`, and it did not re-latch over the following 100 s.

**Where it is met in practice: a kind applied together with the domain it looks up.** When a
domain and a kind that resolves `domainId` (for example an `IdentityProvider`) are applied at the
same time, the second kind's first create can run its lookup before the domain exists. The lookup
finds nothing, the create is declined, and the resource then reports itself up to date for ever
without trying again. Measured in acmp's child-sso-federation case f with oasgen-provider 1.16.0:
4 of 9 runs latched, and every failure was this. It was also measured on 1.11.0, so this is a race,
not a regression. Removing only `krateo.io/external-create-not-requested` made the `IdentityProvider`
Ready in 25 s and the whole set Ready in about two minutes (runs 50523165666 and 50523169358).

**Fixed in oasgen-provider 1.17.0** (#1307, which retries a declined create). In all five latched
instances on 1.16.0 the annotations satisfied its predicate (not-requested equal to or later than
pending, no succeeded or failed), and on 1.17.0 the same case passed 5 of 5. On 1.16.0 and earlier,
the annotation removal above is the recovery.
Ordering the kinds so that the domain is applied first would only hide the race, so this chart does
not do it.

**What the release does to the vendor is not fully settled, and this section does not pretend
otherwise.** The runtime may re-dispatch the create after recovery (unstructured-runtime #191). How
many writes that produces is **disputed**: core-provider's reading of the runtime is that `Create`
is called twice deterministically, while a measured POST-kind release issued **exactly one `POST`,
answered `201`**. Those cannot both be unconditional. The likely discriminator is the kind's verb
shape, which neither statement names, and no one has run the arm that would settle it. An earlier
revision of this section asserted the "twice, deterministically" reading as established fact; it is
a reading, and it is recorded here as one.

Where a second create *is* dispatched, what it does depends on how the id is assigned:

| created with `PUT` (id is in the path, so a second create overwrites — release is safe) | created with `POST` (id assigned by Keystone, so a second create would be a new object — unless the vendor refuses it) |
|---|---|
| `IdentityProvider`, `FederationProtocol`, `Mapping`, `RoleAssignment`, `GroupRoleAssignment` | `IdentityApplicationCredential`, `IdentityDomain`, `IdentityGroup`, `IdentityProject`, `IdentityRole`, `IdentityUser` |

**Keystone refuses it.** Against real Keystone 29.1.0, a duplicate create by name was answered `409`
on all six POST endpoints — application credential, domain, group, project, role and user — leaving
exactly one object each, with a never-created name as the zero control. So on that Keystone the
duplicate does not materialise, and the PUT/POST split above does not translate into a PUT/POST
split in outcomes.

An earlier revision of this section claimed a duplicate `IdentityApplicationCredential` would leave
an unrecoverable live credential, on the reasoning that Keystone returns an application credential's
secret only at creation. **That was wrong** — the second create is refused before any credential
exists. The reasoning about the secret is correct and is why the credential is worth supplying
yourself (see the application credential section above); it was the premise that a duplicate would
be *created* that failed.

**The scope that was measured, which the sentence above does not carry on its own.** The
application-credential arm was run **per-user, as the admin user**: it establishes that Keystone
refuses a duplicate *within one user's credential namespace*. That is the operative scope for the
hazard in this section — a re-dispatched create comes from the same Custom Resource, so it carries
the same `spec.user_id` and lands in the same namespace — but it is narrower than "Keystone refuses
this duplicate" read generally. Two different users creating the same-named credential was not
tested and would most plausibly be allowed, since the endpoint is per-user by construction
(`/users/{user_id}/application_credentials`); neither was the non-admin path. The other five arms
had their own scopes: domain by an all-domains name filter, group, project and user by name with no
`domain_id`, and role by matching an unfiltered list client-side.

**What is still true, and why this section remains.** The refusal is **Keystone's** uniqueness rule,
not a guarantee from this chart: it was measured on one version, the chart pins no Keystone version,
and a vendor that assigns ids server-side without a uniqueness constraint would duplicate instead. The
chart contributes nothing to preventing it. So treat the refusal as the current behaviour of a
dependency rather than as protection, and do not clear the annotation on a POST-created kind
casually — verify the object count afterwards.


**Status of the underlying defects.** #1302 is fixed in **oasgen-provider 1.17.0** (`f441413`,
#1307): the tag contains that commit and 1.16.0 does not, and acmp's case f passed 5 of 5 on 1.17.0
where 1.16.0 latched 4 of 9. unstructured-runtime #191, the possible second create after a release,
is closed; its fix is in unstructured-runtime v1.51.1, which oasgen-provider 1.16.0 and 1.17.0 pin.
So on 1.17.0 a latched resource should not need this step at all. On an older provider, the
annotation removal is still **not a supported remedy**, even though it is measured to release the
latch: clear it deliberately rather than casually, and verify the object count afterwards.

## `auth-bridge` reporting Ready does not mean Keystone is usable

The `auth-bridge` readiness probe (`GET /_bridge/ready`) reports whether the bridge itself is
serving. It is **deliberately independent of whether Keystone accepts the credentials** — that is
reported separately by `GET /_bridge/auth`, which returns **503** while they are still being
rejected.

This is intentional: a readiness probe that failed whenever a dependency was unavailable would make
the whole chart unready on any Keystone blip. But it means **`kubectl wait --for=condition=Ready` on
the Deployment is not a signal that requests will succeed.** On a cold start — a fresh install, or
anything that restarts Keystone — the bridge becomes `Ready` first and clients that begin immediately
get connection timeouts, not clean errors.

**If you are automating against this chart, gate on the auth endpoint, not on pod readiness:**

```bash
kubectl wait --for=condition=Ready pod -l app.kubernetes.io/name=auth-bridge --timeout=120s
# ...and then, separately, that Keystone is actually accepting the credentials:
until kubectl exec deploy/<release>-auth-bridge -- \
      curl -sf -o /dev/null http://localhost:8080/_bridge/auth; do sleep 5; done
```

Observed as intermittent client timeouts confined to first-install runs; the endpoint exists
precisely so that a caller can distinguish "serving" from "serving and authenticated".

## Known limitations from oasgen-provider #1296

The runtime does not resolve lookup-supplied values on **read** paths — only on create, update and
delete. Three kinds in this chart are affected, in two different ways.

Note which versions each applies to: `IdentityGroupRoleAssignment` and `IdentityGroup` are affected
in **0.4.3 and earlier** as well as here, while `IdentityProject` is affected **only from this
version**, because its lookup is introduced by the same change that documents it. If you are on
0.4.3, two kinds are affected, not three.

### If a domain delete hangs, find out which of two causes you have — they have opposite remedies

Both present as "the CR will not go away, the finalizer is held". **The remedy for one is wrong and
potentially harmful applied to the other**, so check before acting:

| | the domain **exists** at Keystone | the domain may **not** exist |
|---|---|---|
| what you see | `DELETE /v3/domains/{id}` sent repeatedly, answered **403** | **no DELETE is ever sent**; a lookup goes out instead |
| CR condition | normal reason; the resource was `Ready` with its id stored | reason is `DeletionWaitsOnCreateOutcome` |
| cause | Keystone refuses to delete an **enabled** domain (below) | the runtime deliberately blocks deletion while a create whose outcome was never answered is outstanding |
| remedy | set `spec.domain.enabled: false`, let the update land, **then** delete | clear the create-pending annotation, which is the documented way out |

**Do not clear the annotation to unstick a live domain.** That remedy exists for a resource whose
create may never have happened; applying it to a domain that demonstrably exists tells the runtime
something untrue about it. If a `DELETE` is reaching Keystone and being refused, the resource exists
and the second row does not apply.

The quickest discriminator is the request log: **a refused DELETE means the first row, no DELETE at
all means the second.**

**Both rows are now measured on this branch with oasgen-provider 1.16.0.** The first is below. The
second (child-sso-federation run 50516129448): a create answered `503` by a fault proxy that never
forwarded it, so Keystone held no such domain. Before the delete the reason was
`CreateOutcomeUnknown`; after it, `DeletionWaitsOnCreateOutcome`. Events, in order:
`AbsenceInferredFromUnmatchedListing` (the findby answered `200` with no match),
`CannotCreateExternalResource` (`503`), `CannotInitializeManagedResource`,
`DeletionWaitsOnCreateOutcome`. The hold is deliberate in the controller runtime and has **no time
limit**, so it does not clear on a resync. Removing only `krateo.io/external-create-pending`
released it at once: CR gone, 0 `POST`, 0 `DELETE`, 0 domains before and after.

**Why a no-match is not taken as proof of absence here, and will not be.** oasgen can be told a
findby's empty answer is authoritative (`absenceIsAuthoritative`), which would let this delete finish
on its own. This chart cannot honestly say so, for three independent reasons: oasgen refuses the
declaration for these findbys, which match on any identifier rather than all of them (and must,
since `domain.id` cannot be matched before the create); Keystone lets a domain or project be renamed,
so a name match is not stable; and whether Keystone's name filter is case-insensitive is unmeasured.
The manual step is the price of not releasing a finalizer over a domain that may exist.

This path is **new with this branch**. Published 0.4.3 has no findby, and the same unknown-outcome
delete completes there in 0–5 s without sending a `DELETE`, and that speed has a cost: when the create
did reach Keystone and only its answer was lost, 0.4.3 releases the CR with no `DELETE`, leaves the
domain in Keystone, and a re-apply then fails with `409` (child-sso-federation run 50517722692). This
branch adopts that domain instead, so the hold is the safe side of the trade.

### Deleting an `IdentityDomain` does not disable it first (pre-existing, not #1296)

Keystone refuses to delete an enabled domain. This chart's `delete` issues `DELETE /v3/domains/{id}`
without disabling it, so Keystone answers **403** and the controller retries indefinitely while the
finalizer is held — measured on **published 0.4.3 as well as this branch** (child-sso-federation runs
49905646161 and 49905585539: 11 DELETEs in 182 s, the domain still present at Keystone). A domain is
enabled unless you say otherwise, so this affects **any** domain this chart created.

`DomainSpec` already exposes the field, and its own description states the rule — *"Domains must be
disabled (enabled:false) before they can be deleted"* — so the constraint was known when the schema
was written and nothing acts on it.

Re-measured on oasgen-provider **1.16.0** with the same result on both builds: 11 DELETEs in 182 s
on published 0.4.3 and 11 in 183 s on this branch, every one `403` (child-sso-federation runs
50516907592 and 50516115981). This branch does not change the healthy delete path.

**Workaround:** set `spec.domain.enabled: false`, wait for the update to be applied, and only then
delete the CR. Measured on this branch and 1.16.0 (run 50516920478): the update reached Keystone,
then one `DELETE` answered `204`, the CR was gone in 6 s and no domain remained.

This is **not** caused by oasgen-provider #1296 and is not fixed by it. Doing it in one step is
declarable through `deleteApiRef`, but only on an oasgen-provider install configured for delegation —
see the first section of this README.

### `IdentityGroupRoleAssignment` cannot be observed (ships enabled)

Its `get` addresses `/projects/{project_id}/groups/{group_id}/roles/{role_id}`, and **all three path
ids come from lookups** with no spec field to fall back on. On the read path they are dropped, the
path keeps three unresolved placeholders, and the request is refused before it is sent. The `create`
(a `PUT`) and `delete` do resolve, so **the grant is really made at Keystone and the CR then never
reaches a successful observe** — it does not go `Ready`.

**Evidence, stated precisely:** the declaration above is read from the shipped chart, and the
runtime's behaviour on read paths is established from its source. The *consequence* — that the kind
never goes `Ready` — follows from those two, and **has not been observed on a running cluster**: no
test run has yet enabled this kind. It is a defect found by reading, not by a failure report. If it
holds, it needs no name collision and no timing window and affects every instance from its first
reconcile. `restdefinitions.group_role_assignment.enabled` is **`true` by default**, so a default
install is affected. Until #1296 is released, set it to `false` and grant group roles outside this
chart, or use `IdentityRoleAssignment` (user-to-project), which addresses its path from spec fields
and is unaffected.

### `IdentityGroup` and `IdentityProject` adoption is not domain-scoped

`IdentityGroup` declares a domain filter on its lookup, but the filter **does not reach the wire**:
the runtime does not resolve it on the read path. The request that goes out
is `GET /v3/groups?name=<name>`, across **every** domain.

Measured on released **0.4.3** and on the branch for #42 (child-sso-federation runs `49887312977`
and `49887306609`):

| same-named groups in other domains | result |
|---|---|
| none | correct: the group is created in the declared domain |
| exactly one | **it is adopted, whatever its domain**, and its id is stored |
| two or more | the reconcile fails closed (`matched 2 or more items on the declared identifiers`) and the CR wedges with nothing created |

So the outcome depends on what already exists when the CR **first reconciles**, not on the order
Keystone returns rows in.

**Do not size your exposure by how many duplicate group names you have — the count works backwards
here.** *Exactly one* same-named group elsewhere is the dangerous case, because it is adopted
silently; *many* produce a visible wedge instead. A deployment with widespread duplicate names is
easier to notice, and a deployment with a single stray duplicate is the one that quietly binds to
the wrong object. `spec.domain` is required and `GroupSpec` has no `domain_id` field, so
every install uses the affected path — no configuration avoids it.

**How exposed you are depends on your topology:**

- **One Keystone per tenant** — a collision needs two same-named groups in two domains of that
  tenant's own Keystone, for example a tenant admin creating `admins` in `Default` as well as in the
  domain the CR declares. Possible, but it takes a deliberate act.
- **One Keystone shared across tenants** — this is the exposed case. Per-tenant domains normally
  carry the same group names (`admins`, `viewers`), so *exactly one same-named group elsewhere* is
  the common state rather than the unusual one.

Until #1296 is released, on a shared Keystone either keep group names unique across domains, or
create groups outside this chart. Note that the fail-closed path is not a safe fallback: it wedges
the CR with nothing created.

The same shape would apply to any lookup added for `IdentityUser`, with a worse blast radius, since
user names are unique only within a domain and `Default` already holds the service users — see the
note in `templates/rd-user.yaml`.

## Examples

- [examples/composition](examples/composition/README.md) — install the operator as a
  Krateo Composition.
- `chart/samples/identity-resources.yaml` — example `Identity*` CRs.
- `chart/samples/federation.yaml` — a full OS-FEDERATION trust as CRs (validated live,
  GitHub → Keycloak → Keystone → Horizon).

Guided walk-through with a Horizon screenshot: [docs/quickstart.md](docs/quickstart.md).

## Docs

- [docs/index.md](docs/index.md) — the map
- [docs/overview.md](docs/overview.md) — architecture: KOG pipeline, `Identity*` naming, the auth-bridge, federation
- [docs/usage.md](docs/usage.md) — install (Helm or Composition), the `clouds.yaml` Secret, the first CR, federation gotchas
- [docs/configuration.md](docs/configuration.md) — the whole values surface
- [docs/api.md](docs/api.md) — the `CompositionDefinition`, `RestDefinition`, and generated `Identity*` CRDs
- [docs/examples.md](docs/examples.md) — examples index
- [docs/release.md](docs/release.md) — how a release ships
- [docs/log.md](docs/log.md) — curated history
- [docs/quickstart.md](docs/quickstart.md) — install and see a resource in Horizon

## Develop & release

`helm lint chart` locally (it also validates `values.schema.json`). A plain-SemVer tag
(`X.Y.Z`, **no** `v` prefix) matching `chart/Chart.yaml` `version` triggers the
[`release-chart`](.github/workflows/release-tag.yaml) workflow, which packages and pushes
the chart to `oci://ghcr.io/krateo-blueprints/charts/openstack-keystone-operator-kog` — the
artifact the `CompositionDefinition` points at. Release runbook:
[docs/release.md](docs/release.md). To test a commit before its tag, `prerelease.yaml` (dispatch) publishes
`X.Y.Z-main.g<sha7>` to GHCR only, with the stamped CompositionDefinition as a run artifact
([docs/release.md](docs/release.md), "Pre-releases").

## License

Apache-2.0 — see [LICENSE](LICENSE).
