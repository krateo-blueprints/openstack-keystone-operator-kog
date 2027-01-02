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
drift on them, including a tag added out of band, is restored). See [docs/api.md](docs/api.md#identityproject-tags-060).

Full picture: [docs/index.md](docs/index.md) and [docs/overview.md](docs/overview.md).

## Install

Requires **oasgen-provider >= 1.18.0**: `IdentityUser`, `IdentityGroup`, `IdentityProject` and
`IdentityGroupRoleAssignment` need lookups on reads, which older versions don't run (from 1.16.0; 1.18.0 is the
oldest version tested). CI reads this minimum, so keep it the one place the version is stated.

Prereq — Krateo's KOG provider and a `clouds.yaml` Secret:

```bash
helm repo add krateo https://charts.krateo.io && helm repo update
helm upgrade --install oasgen-provider krateo/oasgen-provider -n krateo-system --create-namespace
kubectl -n krateo-system create secret generic keystone-clouds --from-file=clouds.yaml=clouds.yaml
```

The auth-bridge answers only callers that send its token, so name the Secret with that token in the `tokenRef` of every
`Identity*Configuration`. The chart makes it: `<credentials Secret>-caller-token`, key `token`.

**Updating from 0.6.0 or earlier: keep this order**, or the bridge refuses every call with 401 until the token is named:

1. oasgen-provider 1.18.0 or newer.
2. The token: make the Secret, name it in the `tokenRef` of every `Identity*Configuration`, and wait until the resources are `Ready`.
3. This chart.

Steps and settings: "The caller's token" in [docs/configuration.md](docs/configuration.md).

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
apiVersion: identity.openstack.krateo.io/v1alpha1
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

**Needs 0.7.0 or newer.** Up to 0.6.0 the cluster dropped the part of the definition that reads the
Secret, and every create of this kind was refused with 400.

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

## The password of an `IdentityUser` from a Secret

```yaml
spec:
  user:
    name: reporting
    domain_id: default
    password_ref:
      name: reporting-password
      key: password
```

The password is read from that Secret on create and on update. When the Secret changes, the controller sets the new
password in Keystone at its next reconcile; nobody edits the resource. `password_ref` wins over `password`, and the
pointer itself never reaches Keystone. Use a generated password of at least 32 characters.

- Setting a password in Keystone ends **all** sessions of that user. Up to oasgen-provider 1.21 the controller looks at the
  Secret's version, not at its value, so any write to the Secret, even a label, sets the password again: don't touch it between
  changes. From 1.22.0 only another value does.
- **`Ready` doesn't prove that the user has the Secret's password.** Keystone never shows a password, so when the controller
  first sees the user it only remembers the Secret as it is at that moment, and sends the password after the next change. The
  user silently keeps its earlier password if the Secret changed
  - during an interrupted create, until the object is `Ready` (a few minutes), or
  - before an existing user was [handed over](#hand-an-existing-user-over-to-an-object) to the object, for example after a restore.

  So change the Secret only when the object is `Ready` and has `status.resolvedResolversDigest`. If it's too late, give the
  Secret another new value. After a hand-over, changing the object's `email` or `description` also works: that sends the
  password the Secret holds now.
- Where no gap is acceptable, use two users with the same roles that take turns: give the unused one its new password,
  wait until it is Ready, point the clients at it, and change the other one only after all clients have moved.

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

## When a create or a delete gets no clear answer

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

### Deleting an `IdentityDomain` does not disable it first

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

Doing it in one step is
declarable through `deleteApiRef`, but only on an oasgen-provider install configured for delegation —
see the first section of this README.

### Which kinds wait for you after a create without an answer

If Keystone answers 500 or the connection breaks during a create, nobody knows whether the thing exists.

| Kind | Keystone made it | Keystone didn't make it |
|---|---|---|
| `IdentityRole`, `IdentityApplicationCredential` | waits for you | waits for you |
| `IdentityDomain`, `IdentityProject`, `IdentityGroup` | found by its name, `Ready` | waits for you |
| all others | `Ready` by itself | created again, `Ready` by itself |

A waiting object isn't `Ready` (reason `CreateOutcomeUnanswerable` or `CreateOutcomeUnknown`). No second one is made. A 401 from the
auth-bridge isn't such a case: nothing was created, and the create is sent again.

Look in Keystone for the name first. If it isn't there, remove the mark, and the object is created at the next attempt:

```sh
kubectl annotate <resource> <object> -n <namespace> krateo.io/external-create-pending-
```

If it is there, and nothing else uses it, delete it in Keystone before you remove the mark; otherwise the new create gets a 409.

### `IdentityFederationProvider`: the domain is fixed at the create

`domain_id` and `domain` only count when the identity provider is made. The cluster refuses another `domain_id`: delete the object
and create a new one. If you add a `domain_id` later that isn't the provider's own, nothing is moved and the object isn't `Ready`
(`DriftNotConverging`, `identity_provider.domain_id`); remove it again.

Up to 0.6.0 no edit of an object with `domain_id` reached Keystone, not even `enabled: false`. **Such an edit doesn't arrive by
itself after the update to 0.7.0**: the controller has given up on it (`DriftNotConverging`). Check what the object says, then
either edit it once more, which sends everything, or remove the controller's two marks:

```sh
kubectl get identityfederationproviders.identity.openstack.krateo.io -A     # the ones that aren't Ready
kubectl annotate identityfederationproviders.identity.openstack.krateo.io <object> -n <namespace> \
  krateo.io/drift-repeats- krateo.io/drift-signature-
```

### `IdentityUser`: an interrupted create recovers, a foreign user is never taken over

If Keystone answers 500 or the connection breaks while a user is created, nobody knows whether the user
exists. The controller then looks for the user **this object** created, and adopts it or creates it again.
A new attempt waits about two minutes, so that a late create can still appear.

To recognise its own user, the create writes the object's UID into the user as `krateo_owner_uid`. Keystone
stores such extra attributes and shows them to everybody who may read the user.

| A user with this name already exists | Result |
|---|---|
| in the same domain, not created by this object | refused: Keystone's 409 stays on the object, the user isn't touched |
| in another domain | no conflict: a second user is created, the other isn't touched |

Limits:

- An object that is applied again while its user still exists, for example after a restore from a backup, has a
  new UID and is refused with 409. Hand the user over to it (below), delete the user, or use another name.
- If `spec.user.name` or `spec.user.domain_id` is changed between an interrupted create and its recovery, the
  first user is not found and stays in Keystone.
- Whoever may edit users in Keystone can also change `krateo_owner_uid`.
- Users created with 0.6.0 or earlier have no marker. They keep working, and are deleted, by the id in the status.

#### Hand an existing user over to an object

1. Check that the user really belongs to this object: from then on the object changes it and deletes it.
2. As a Keystone administrator, write the object's UID into the user:

```sh
uid=$(kubectl get identityusers.identity.openstack.krateo.io <object> -n <namespace> -o jsonpath='{.metadata.uid}')
curl -sS -X PATCH "$OS_AUTH_URL/users/<user id>" -H "X-Auth-Token: $OS_TOKEN" -H "Content-Type: application/json" \
  -d "{\"user\": {\"krateo_owner_uid\": \"$uid\"}}"
```

3. The object becomes `Ready` at its next attempt. With `password_ref`, wait for both:

```sh
kubectl wait identityusers.identity.openstack.krateo.io <object> -n <namespace> --for=condition=Ready --timeout=15m
kubectl wait identityusers.identity.openstack.krateo.io <object> -n <namespace> --for=jsonpath='{.status.resolvedResolversDigest}' --timeout=15m
```

4. Only now change the Secret. The user still has the password it had before the hand-over; if the Secret already holds another
   one, the object is `Ready` and the Secret's password is refused
   ([why, and the way out](#the-password-of-an-identityuser-from-a-secret)).

Without `password_ref` the user keeps its password until something in the object changes.

### `IdentityGroupRoleAssignment`: what is granted and what is revoked

- Project and group are looked up by name **inside the domain you name**. The same name in another domain is never
  touched, and a name that doesn't exist is an error on the object, not a grant elsewhere.
- The object records the ids it granted (`status.project_id`, `group_id`, `role_id`) and revokes exactly these,
  also if the project or the group was renamed in the meantime. After a rename the object isn't `Ready`: its name
  doesn't exist any more.
- **Don't give a name to another project or group while an object uses it.** The object follows the name: the new
  one gets the role, and the renamed one keeps it until somebody removes it by hand. A group that was deleted and
  made again is fine: the new one gets the role.
- Its fields can't be changed: the cluster refuses the edit. Delete the object and create another one. Otherwise
  the old role would stay with the group, unseen.
- If the group already has the role, the object takes it over and revokes it when the object is deleted.
- **Check Keystone if you delete an object that was never `Ready`.** Its ids may not be recorded yet. If the lookups
  then fail as well (Keystone is down, or something was renamed), the object goes and the role stays. The controller
  reports it in an event, `OrphanedExternalResourcePossible`.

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
