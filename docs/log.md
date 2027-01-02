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

## 2027-01-02 — 0.7.0: a user's password from a Secret, and the caller's token of the auth-bridge

- **A user's password from a Secret:** `IdentityUser` accepts `user.password_ref`, read on create and on update. A changed Secret is
  enough to change the password in Keystone. README, "The password of an `IdentityUser` from a Secret".
- **What:** the auth-bridge can require the caller's token (`authBridge.callerToken`), and does by default. A Job of the chart makes the
  Secret once; or you name one of your own. See "The caller's token" in [configuration.md](configuration.md).
- **The auth-bridge accepts only request paths that begin with a slash** (else 400), and ends a request whose caller leaves inside a
  chunked body. It tells a refused caller that the connection ends (`Connection: close`). Otherwise the controller could send its next
  create on a connection that was being closed, got no answer, and the object could stay at `CreateOutcomeUnanswerable`. Only
  `IdentityRole` and `IdentityApplicationCredential` stayed there, because the controller can't look them up. No published version
  had this fault: 0.6.0 refuses nobody. Creates that lose their answer for another reason: README, "Which kinds wait for you".
- **`IdentityFederationProvider` with `domain_id` can be edited.** Every edit was refused by Keystone with 400, because the update
  repeated `domain_id`: a new description or issuer never arrived, and a provider switched off with `enabled: false` stayed on in
  Keystone. Objects with `domain`, or without a domain, were not affected. The update no longer sends `domain_id`, and the cluster
  refuses a change of it. **An edit that was refused before doesn't arrive by itself after the update**: README,
  "`IdentityFederationProvider`: the domain is fixed at the create".
- **Upgrading:** point the `tokenRef` of every Configuration at that Secret. configuration.md has the steps, one of them without a gap. First oasgen-provider 1.18.0 or
  newer, then the token, then this chart.
- 0.7.0 also contains the corrections of 2027-01-01 below.

## 2027-01-01 — a dropped Secret mapping, and a user create that got stuck

**Application credentials.** The Secret resolver of `secret_ref` stood under `requestFieldMapping`. Entries of that
list have no `resolver` field in the RestDefinition CRD, so the API server removed it without an error and the
Secret was never read. It now stands under `fieldMapping`. The body also carried `user_id`, which Keystone 2026.1
refuses; a `requestTransform` keeps it out. `hack/check-resolver-shape.py` had read both lists as equal and is
corrected. `hack/check-restdefinition-fields.py` is new: it compares every field of every RestDefinition with the
CRD of the declared minimum oasgen-provider.

The new check found two more lost fields: `when` on the `domainId` lookups of `IdentityProject` and
`IdentityFederationProvider`. An object whose `domain` and `domain_id` name different domains was therefore created
in `domain`. It never became `Ready`: the controller then tried to move it to `domain_id`, which Keystone refuses
with 400. The guard now stands in the resolver, and `domain_id` wins, as the definitions always said. Objects with
only one of them, or with both naming the same domain, are unchanged.

**Users.** After a 500 or a broken connection during the create, `IdentityUser` stayed stuck until
`krateo.io/external-create-pending` was removed by hand, because it had no findby. A findby by name would take over
somebody else's user: its password would be overwritten, and it would be deleted with the object. So the create writes the
object's UID into the user (`krateo_owner_uid`), and the findby returns only the user that carries it. A name that
is taken stays a 409. Limits: README, "an interrupted create recovers".

**Minimum oasgen-provider 1.18.0** (was 0.58.0). Lookups on reads work from 1.16.0 (issue 1296), so the domain
filters of `IdentityGroup` and `IdentityProject` now reach Keystone.

**Roles for groups.** `IdentityGroupRoleAssignment` granted the role but never became `Ready`. Issue 1296 didn't
repair it: the controller decides whether a `get` can be addressed without running lookups, and all ids of this
one came from lookups. The kind now finds the grant in `GET /role_assignments`, keeps the ids in its status and
revokes by them. An object whose role is there already becomes `Ready` too; that needed an `update`, which repeats the
grant. Each assignment is flattened first (`responseTransform`): `group` and `role` are objects in Keystone's
answer, oasgen typed the status after them, and the cluster refused every status (found on a cluster, not by a check;
`hack/validate-findby-identifiers.py` refuses that shape now). Its fields can no longer be edited, because an edit left the old role with the group.
`hack/test-findby-adoption-contract.py` and `hack/validate-findby-identifiers.py` had accepted such a `get`; both refuse it now.

## 2026-12-25 — 0.6.0: native Keystone tags on IdentityProject

`IdentityProject` accepts `spec.project.tags`, an array of strings written to Keystone's own project tags
on create and on update (Keystone's `PATCH /projects/{id}` replaces the whole list). The get response
carries them too, so drift is seen and the update restores the spec's list. A `key=value` tag is the string
`key=value`. The array is declared `uniqueItems: true`, which the controller reads as a set: order-
insensitive and exact, so a tag changed, removed or added out of band is drift, with no sort transform.
Measured with the real comparer of rest-dynamic-controller 1.0.0 (oasgen-provider tag 1.0.0): equal and
reordered tags give no drift; changed, removed, added (first, middle or last) and duplicated remote tags
give drift. Keystone's tag limits (80 tags, unique, 1-255 characters, no `/` or `,`; `keystone/resource/schema.py`) are in the request schema, so a bad tag is refused at admission. Needs a controller >= 0.62.0; before it the list is compared positionally. Additive: a project
without `tags` is unchanged. Gated in CI by `hack/test-project-tags.py` (the rendered CRD schema, the verbs'
transforms and a model of the set rule, with negative controls).

Run against a live Keystone on 2026-12-26 (OpenStack 2026.1): tags set by the CR are read back from Keystone's
API; a tag removed, added or changed out of band is restored; 81 tags, a 256-character tag, an empty tag and a
tag with `/` or `,` are refused at admission; deleting the CR deletes the project.

## 2026-12-23 — the schema declares all 11 kinds

`restdefinitions.group_role_assignment`, `identity_provider`, `mapping` and `federation_protocol` were in `values.yaml` but not
in `values.schema.json`. core-provider builds the Composition's CRD from the schema, so a server-side apply that named one of
them was refused ("field not declared in schema"), and any other apply dropped it. All four are on by default, so a Composition
that did not name them worked. `hack/check-schema-declares-values.py` now refuses such a gap.

## 2026-12-22 — `authBridge.osInterface` is required, with no default

The default was `internal`, which works only where the OpenStack internal endpoints are reachable. Anywhere else the proxy
found no endpoint, and only at request time. The chart now refuses to render without the value, naming the key, unless the
proxy is off. openstack-neutron-operator-kog 0.4.1 made the same change.

**Upgrading:** a Helm install that never set it adds `--set authBridge.osInterface=internal` to keep its behaviour. A
Composition created with an earlier version already carries `internal`, because the API server wrote the old default into it.

## 2026-12-19 — the unknown-outcome delete hang is a deliberate hold, not a defect, and it is measured

The 2026-12-16 entry below named two candidate Observe branches for the wedged delete, (A) and (B),
and preferred (B). **Neither is what happens.** Measured on this branch with oasgen-provider 1.16.0
(child-sso-federation run 50516129448): the findby answered `200` with no match, the reason moved
from `CreateOutcomeUnknown` before the delete to `DeletionWaitsOnCreateOutcome` after it, and the
controller runtime holds the finalizer deliberately and without a time limit while a create's outcome
is unanswered. It is not unstructured-runtime #190 (a separate defect, being fixed there), and a resync
does not release it. Removing `krateo.io/external-create-pending` released it at once with 0 `POST`,
0 `DELETE` and 0 domains before and after. That is now documented in the README as the recovery.

**The no-match is not declared authoritative.** `absenceIsAuthoritative` would let the delete finish on
its own, and this chart cannot make that assertion: oasgen refuses it for a findby that matches on any
identifier, Keystone domain and project names are renamable, and the name filter's case handling is
unmeasured. The hold is the safe reading.

**The healthy delete is unchanged by this branch**, measured on both builds against 1.16.0: 11
`DELETE`s in 182 s on 0.4.3 and 11 in 183 s here, all `403` because the domain is enabled. The
two-step route (disable, then delete) measured here: one `DELETE`, `204`, CR gone in 6 s.

**Correction to the 2026-12-16 entry below and the README:** "a RestDefinition cannot declare
[disable, then delete] today" is wrong. `deleteApiRef` declares it. The real constraint, which that
entry's last sentence did record, is that delegation works only on an oasgen-provider install
configured with `rdc.env.URL_SNOWPLOW`, `rdc.env.URL_AUTHN` and an `authn`-audience token. The
default ships none of them (oasgen-provider #262, installer #578). A delegated delete is therefore
opt-in future work, behind a values flag, with today's delete as the default.

**Measured later the same day: 0.4.3's fast delete orphans.** With a create that reached Keystone
but whose answer was lost, published 0.4.3 reported the outcome as unanswerable, released the CR in
1 s without sending a `DELETE`, left the domain in Keystone, and a re-apply then failed with `409`
(child-sso-federation run 50517722692). This branch adopts that domain through the findby instead.
So the hold above is the safe side of the trade, not a regression.

**Case f, the remaining failure, is not this branch's.** An `IdentityProvider` applied with its
domain can decline its first create before the domain exists and then stay latched (oasgen-provider
#1302). Measured on 1.16.0 at 4 of 9 runs and on 1.11.0 too; on 0.4.3 the case cannot pass at all.
Removing `krateo.io/external-create-not-requested` recovers it in about 25 s. The fix is oasgen-provider
#1307, released in **1.17.0**, where acmp's case f then passed 5 of 5; see the README section on
clearing the create-pending annotation.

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

## 2026-12-16 — IdentityDomain and IdentityProject adopt an object that already exists

Both kinds had no findby, so the only existence check was `get /{id}` with the id taken from
`status.<envelope>.id` -- absent before the first successful create. A domain or project that
already existed, or a create whose answer was lost (Keystone answering 5xx while starting), left the
CR `Ready=False` with "cannot determine creation result, and never will", permanently.

Neither OAS asset had anything to find by: `/domains` and `/projects` declared `post` only. Both now
declare the list operation and a list schema whose item declares real properties (`additionalProperties:
true` is what hid the IdentityRoleAssignment bug).

**The response mappings are load-bearing, and this is the part worth remembering.** Keystone's
envelope means the identifiers are `domain.name` / `project.name` while a list item is flat.
rest-dynamic-controller normalises items before matching (`normalizeItems` -> `NormalizeResponseBody`,
`4371d7e`, first tagged 0.25.0 -- `0.24.0` is the last tag without it, so this repo's `>= 0.58.0`
floor is well clear) **but only when the findby declares response mappings**. With none it compares
the raw item against the identifier path verbatim, nothing matches, and a no-match is acted on by
CREATING. Confirmed by oasgen-provider along the call chain, not from the matcher alone: `isInResource`
carries a TODO implying no response normalisation exists, and reading it by itself gives the wrong
answer. `inResponse: id -> status.<envelope>.id` is needed for a second reason -- it populates the id
an adopted object's get, update and delete all take `{id}` from.

Identifiers were NOT touched: oasgen's RestDefinition CRD makes them immutable, so changing them
fails `helm upgrade` on every existing install. `identifiersMatchPolicy` stays at its default OR,
because `<envelope>.id` is not in the create body and can never resolve in spec, so AND would refuse.

**Name-only matching is safe for domains and NOT for projects.** Keystone domain names are globally
unique; a project name is unique only within a domain. `IdentityProject`'s findby therefore filters on
`domain_id` as well as `name`, from `spec.project.domain_id` when the CR gives it and from the existing
`domainId` lookup when it names a domain instead -- complementary because rdc skips a mapping whose
source is absent, so an explicit id still wins and still costs no extra call. Dropping that filter
leaves `hack/validate-findby-identifiers.py` **green** while adopting a same-named project from
another domain, which is why `hack/test-findby-adoption-contract.py` exists and is a separate gate.

Runtime adoption is not tested in this repository -- there is no rdc and no Keystone in CI. It is
tested against a real Keystone in acmp's child-sso-federation #38 case (f), where 0.4.3 is the
failing baseline.

Incidental: `ProjectSpec.domain` carried two `description:` keys, so the generated CRD showed the
wrong one ("Owning domain ID") on a field that takes a name.


### Refuted at runtime the same day: the project filter never reaches the wire

acmp's child-sso-federation run 49875692648 sent `GET /v3/projects?name=…` with **no `domain_id`**
and adopted a same-named project in another domain. Cause, from oasgen-provider (#1296): rdc's
`Observe` never runs the resolve pass — `resolveRequestFields` is called only from
`CreateWithResult`, `Update`, `Delete` and `createDispatch`. So a **resolver-backed query parameter
on a findby is dropped and the request is sent anyway**, turning a scoped search into an unscoped
one. The declaration here is not wrong; rdc cannot honour it on that path. Response-direction
mappings (`inResponse`) *are* honoured on findby, because `normalizeItems` runs inside `Observe` —
the two directions differ, which is why the earlier entry's response mappings work.

This also means **IdentityGroup has shipped broken since it was enabled**: `GroupSpec` declares no
`domain_id` property at all (`domain` is required, as a *name*), so its filter is resolver-only by
construction, and `name` is its only identifier. A same-named group in another domain is adopted.
No values setting or CR shape avoids it. Worst where it is most likely: per-child domains with
identical group names is the normal data shape for child SSO federation, not a corner case.

Audit of the released chart at tag `0.4.3` (`a7aad2d9`): **`rd-group.yaml` is the only
RestDefinition that declares a findby at all.** IdentityProject, IdentityUser and
IdentityRoleAssignment declare none, so they cannot mis-adopt — they *wedge* instead, since their
only existence check is `get /{id}` with an id that exists only after a successful create.

Measured the same day, on **released 0.4.3 as well as this branch's head** (acmp
child-sso-federation, runs 49887312977 and 49887306609): the group controller puts
`GET /v3/groups?name=<name>` on the wire with no `domain_id`, and a same-named group planted in
another domain first is adopted, its id stored, with nothing created in the declared domain. With
**two** same-named groups present the reconcile fails closed instead — "matched 2 or more items on
the declared identifiers" — and the CR wedges with nothing created. So the outcome turns on what
already exists when the CR first reconciles, **not** on the order Keystone returns rows in; an
earlier draft of this entry said the first match wins, and that run refuted it. Exactly one
same-named object elsewhere is the common case for per-tenant onboarding, not the rare one. The
project control behaved identically (run 49885469714): `GET /v3/projects?name=…`, no `domain_id`,
other-domain project adopted.

A read-only sweep by oasgen-provider then found a **third** affected kind, failing differently and
more plainly: **`IdentityGroupRoleAssignment` cannot be observed at all.** Its `get` takes all three
path ids from lookups with no spec fallback, so on the read path the placeholders are never filled
and the request is refused before it is sent; `create` and `delete` resolve, so the grant is made at
Keystone while the CR never goes `Ready`. No collision and no timing window — every instance from
its first reconcile — and `group_role_assignment.enabled` is **`true` by default**, so a default
install is affected. The **declaration** is verified here against `0.4.3` and `c542c2a`; the
**consequence** is derived from it plus the resolve-pass call sites, and is **not** observed —
`group_role_assignment` has never been enabled in a run. acmp's #38 disables it for scope ("it uses
neither, and each enabled kind adds a controller Deployment to the child"), not because it was seen
failing, so there is no prior Ready=False sighting to lean on. The test that would settle it is
oasgen-provider's: enable the kind against the fix branch and against `0.4.3` as a control, where it
should stay unobservable. Needs no decoy and no ordering, which makes it a cleaner check of the fix
than the group case.

**The sweep added above did not catch it, and has been widened.** It inspected `findby` verbs and
`inQuery` parameters only, so a resolver-only `inPath` on a `get` was outside its own scan — the
same shape of gap as the hardcoded kind list it replaced, found the same way: by someone checking
the place the detector did not look. It now covers both read actions (`get`, `findby`) and both
parameter locations (`inPath`, `inQuery`), and distinguishes the two consequences — an unscoped
request versus a request that is never sent. Write verbs are deliberately not flagged, since they do
resolve; the negative control asserts exactly four warnings rather than ten.

### This branch introduces a delete-path regression, and it is not rdc's

**Do not merge on the strength of the adoption fix.** acmp measured (case g2, `c542c2a`, runs
49900488776 and 49900628339): deleting an `IdentityDomain` whose create returned 503 — outcome
unknown — **never completes**. The finalizer is held past 300 s, `GET /v3/domains?name=…` goes out
during the delete, and no DELETE is ever issued. On published **0.4.3** the same delete completes in
0–5 s with zero requests, and a re-apply then creates the domain once.

Mechanism. `DELETE /domains/{id}` takes its id from `status.domain.id`, which is empty when a create
outcome is unknown, so the delete path cannot be built. On 0.4.3 there is no findby, Observe can
construct no read at all, and the controller releases the finalizer. The findby added here gives
Observe something it *can* run, and it correctly matches nothing. **The adoption fix and the wedge
come from the same declaration.**

What happens next is one of two Observe branches, filed as oasgen-provider **#1299**:

- **(A)** the `external-create-pending` latch reports the object as existing and up to date, so no
  DELETE is issued — this requires the Ready reason to be exactly `Pending`;
- **(B)** ordinary not-found: the runtime dispatches a Create, the deletion guard refuses it with a
  nil error, and the next pass repeats.

**(B) is the better fit, and (A) was my guess.** The measured Ready reason is `CreateOutcomeUnknown`,
not `Pending`, and the domain never latches. I reached for the mechanism I had most recently learned
about instead of the one the evidence pointed at — the measured reason was in the report I was
answering and did not match my explanation. The re-runs dump the annotations and Events while wedged
to settle A from B.

The fix is correspondingly broader than the one first written here: **a CR with a `deletionTimestamp`
that is observed as absent should release its finalizer, whichever branch concluded the absence.**
"A delete must not consult the latch" is necessary and not sufficient — it would leave (B) wedging.

**Sequencing hazard, and it inverts the obvious order: #1296's fix makes #1299 MORE likely to be
met**, because a correctly scoped lookup finds nothing where a widened one found something. Shipping
#1296 without #1299 would give consumers correct scoping together with a higher chance of an
unreleasable finalizer — which on a teardown path is worse than the wrong adoption it fixes, since a
wrong adoption is visible and recoverable while a held finalizer blocks namespace deletion.

**Release plan, as relayed on 2026-12-16 and corrected the same evening: #1296 ships now, #1299
later** — it needs a change in the shared controller runtime, which has no owner or date. An earlier
line here recorded "both ship in one tag"; that relay was withdrawn within minutes, so treat the
plan as reported rather than verified, and re-check it before relying on it.

**So the hazard above is live, and it lands on this branch specifically.** On a #1296-only runtime the
adoption filter is honoured, which is the fix this branch exists for — and the unknown-outcome delete
can still hang, *more* often rather than less, because a correctly scoped lookup finds nothing where a
widened one found something. The hang is the safer of the two failures (nothing is orphaned), but it
holds a finalizer, which blocks CR deletion and therefore namespace deletion.

**That makes merging a judgement call rather than a formality**, and not one to settle inside this
file: on 0.4.3 the unknown-outcome domain delete completes in 0–5 s, and this branch replaces that
with a hang whose remedy has no owner or date, in exchange for correct adoption. (g2) and (g4) are
queued to size how often it is met, which is the number that decision needs.

This refutes a claim made twice in this work — that the domain findby was "sound and already
runtime-proven" because an earlier run showed its request going out correctly scoped. That
observation was real and covered the **read** path only; being correct there says nothing about what
the same declaration does to the delete path.

**The fix is not to drop the findby.** That trades a real adoption fix for a regression and explains
neither. The clean fix is that a delete must not consult the create-pending latch: an object whose
create outcome is unknown, and which a scoped lookup cannot find, must not be reported as existing
*to a deletion*. That is rdc's, so this branch is blocked on **two** oasgen-provider issues, not one.

Queued to bound the claim: (g3) a healthy delete with the id present, which should **not** wedge — if
it does, the regression is broader than "unknown-outcome creates" and this entry is wrong; and (g4)
whether clearing the annotation releases a wedged delete, and whether anything is **created** during
deletion. A create during deletion would be a leak rather than a wedge — an object no CR owns or will
ever remove — and would need its own issue.

**The provider floor was invisible to consumers.** `helm package` strips Chart.yaml comments;
annotations survive. Measured here: packaging this chart keeps `krateo.io/requires-oasgen-provider`
(1 occurrence) and drops the comment beside it (0). So the `>= 0.58.0` floor, stated only in comments,
never reached anyone who installed the packaged chart. It is now an annotation as well.

That is the visibility half only. There is **no mechanism that enforces a provider floor**, and
oasgen-provider's reading is that the obvious one would not work: a `minProviderVersion` field would
be **silently pruned** by the older CRDs that need it, so it would be visible only to versions that
do not — worse than nothing, since it reads as a guarantee. #1296's fix also changes no schema, so
there is no declaration difference for a chart to depend on. In practice the installer pins the
provider centrally; the gap is a hand-installed or lagging cluster, which is what an annotation
serves.

**Checks changed here, behaviour-preserving where noted:**

- `hack/validate-findby-identifiers.py` — **message only**. The old reason said an identifier was
  "not a field of the generated CR spec". The runtime checks spec *then status*, so that reason is
  incomplete; the **conclusion is still right**, because at the moment adoption must decide, status
  is empty. Reworded to say that rather than relaxing the check — relaxing it would bless an `AND`
  policy that breaks adoption.
- `hack/test-findby-adoption-contract.py` — the success line claimed the decoy "is excluded by the
  `domain_id` filter". **Declared is not sent**: that claim was false at runtime. It now states only
  that the filter is *declared*, and prints a WARNING that the wrong-domain case is live today.
- Same file — new **chart-wide sweep**: any findby query parameter whose *only* source is a resolver
  is inert today and fails the check. The kind-by-kind block above it is hardcoded to IdentityDomain
  and IdentityProject, so it could never have seen IdentityGroup, nor a resource added later.
  IdentityGroup carries a loud, dated exemption so the check guards new resources instead of going
  in disabled. Controls run: resolver-only on a non-exempt kind fails; restoring passes; **removing
  the exemption fails**, proving the exemption is what passes group rather than blindness.

`absenceIsAuthoritative` is deliberately **not** declared on either kind. Its precondition is a
findby that can be trusted, and one that silently drops a narrowing filter fails it from the
dangerous side — a false *match*, not a false absence; granting authority would make a wrong adoption
authoritative. It also requires `identifiersMatchPolicy: AND`, and under `AND` every declared
identifier must be present in the item **and** equal the CR's value — so a new CR adopting a
pre-existing object fails on its server-generated id, which is empty until a create succeeds. **`AND`
and first-sight adoption are mutually exclusive for these kinds**; `AND` is right for retrying a
create that never landed, `OR` for adopting what already exists, and there is one policy per verb.
(`identifiers` is immutable on the RestDefinition CRD; `identifiersMatchPolicy` is not.)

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
