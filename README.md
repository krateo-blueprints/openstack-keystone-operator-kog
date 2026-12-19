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
when the schema was written and nothing acts on it. A proper fix needs teardown to express
"disable, then delete" as an ordered pair, which a RestDefinition cannot declare today; until then
the two steps above are the supported route.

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
