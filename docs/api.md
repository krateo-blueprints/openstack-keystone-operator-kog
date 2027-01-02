---
type: API
title: openstack-keystone-operator-kog — API
description: The CompositionDefinition CRD this blueprint registers, the RestDefinition the chart emits per resource, and the shape of the generated Identity* / Identity*Configuration CRDs.
resource: oci://ghcr.io/krateo-blueprints/charts/openstack-keystone-operator-kog
tags: [krateo, kog, keystone, compositiondefinition, restdefinition, crd]
timestamp: 2026-11-18T00:00:00Z
---

# API

Three layers of API are involved: the `CompositionDefinition` that registers this chart
as a Krateo Composition, the `RestDefinition`s the chart emits (one per enabled Keystone
resource), and the `Identity*` / `Identity*Configuration` CRDs Krateo generates from
them.

## `CompositionDefinition` (registration)

[`compositiondefinition.yaml`](../compositiondefinition.yaml) registers the published
chart as an installable Krateo Composition. `metadata.name` is the marketplace join key
and must match the chart name in `chart/Chart.yaml`.

- **Group / Version / Kind:** `core.krateo.io/v1alpha1`, `CompositionDefinition`
- **Spec:**

| Field | Type | Description |
|---|---|---|
| `spec.chart.url` | string | OCI URL of the published chart — `oci://ghcr.io/krateo-blueprints/charts/openstack-keystone-operator-kog`. |
| `spec.chart.version` | string | Chart version to install. |

Applying it makes Krateo derive a Composition Kind from the chart name. Per the crdgen
convention the Composition CR is:

- **Group:** `composition.krateo.io`
- **Version:** `v0-7-0` (derived from the chart version)
- **Kind:** `OpenstackKeystoneOperatorKog` (PascalCase of the CD name, hyphens removed)

Its `spec` mirrors the chart values (`authBridge`, `restdefinitions`) — see
[examples/composition](../examples/composition/README.md) and
[configuration.md](configuration.md).

## `RestDefinition` (emitted per resource)

Each enabled resource renders one `RestDefinition` (`templates/rd-<res>.yaml`):

- **Group / Version / Kind:** `ogen.krateo.io/v1alpha1`, `RestDefinition`
- **Key spec fields:**

| Field | Description |
|---|---|
| `spec.oasPath` | `configmap://<ns>/<release>-<res>/<file>.yaml` — the OAS subset bundled by `configmap-<res>.yaml`. |
| `spec.resourceGroup` | API group of the generated CRD (`identity.openstack.krateo.io`). |
| `spec.resource.kind` | The generated Kind (`Identity*`). |
| `spec.resource.identifiers` | Fields that identify the object (e.g. `project.id`, `project.name`). |
| `spec.resource.additionalStatusFields` | Extra fields surfaced on `.status` (e.g. `project.id`, `project.domain_id`). |
| `spec.resource.verbsDescription[]` | One entry per verb: `action`, `method`, `path`, and `requestFieldMapping` (path param ↔ CR field). |

Example (`IdentityProject`): CRUD verbs `create POST /projects`, `get GET /projects/{id}`,
`update PATCH /projects/{id}`, `delete DELETE /projects/{id}`, with `{id}` mapped from
`status.project.id`.

`IdentityRoleAssignment` has no id of its own: it is addressed by its three ids, and all three verbs
use the same path, `/projects/{project_id}/users/{user_id}/roles/{role_id}`, with
`project_id`/`user_id`/`role_id` mapped from `spec.*`:

| Verb | HTTP | Keystone answers |
|------|------|------------------|
| get | `GET` (Keystone's check) | `204` granted → exists, up to date; `404` not granted → create |
| create | `PUT` (grant) | `204` |
| delete | `DELETE` (revoke) | `204`; a `404` counts as already revoked |

Until 0.4.2 this kind was observed with `findby GET /role_assignments` on flat identifiers. Keystone
lists each assignment nested (`user.id`, `role.id`, `scope.project.id`), so that findby never matched,
the grant was re-sent every reconcile, and the CR never became Ready. See [log.md](log.md).

Federation resources use a client-chosen id in the path (`PUT`), and their `update` verb
is `PATCH` because Keystone's `PUT /OS-FEDERATION/.../{id}` is create-only (returns 409 if
the object exists).

## Generated `Identity*` CRDs

`oasgen-provider` reads each `RestDefinition` and generates two CRDs:

- **`Identity<Res>`** — group `identity.openstack.krateo.io`, version `v3-0`, which oasgen-provider
  derives from the OAS `info.version` (`"3.0"`); measured on a 0.80.0 cluster. Its
  `spec` is the OAS request schema wrapped in the Keystone envelope (`spec.project.*`,
  `spec.user.*`, …) plus a `configurationRef`. Its `status` carries the identifiers and
  `additionalStatusFields` (e.g. `status.project.id`).
- **`Identity<Res>Configuration`** — version `v1alpha1` (fixed, unlike the managed kinds). It carries the bearer token (from the OAS `http`/`bearer`
  security scheme) via `spec.authentication.bearer.tokenRef`. It is the caller's
  token of the auth-bridge ([configuration.md](configuration.md)), not a Keystone token. Create one
  `Configuration` per Kind you use.

Kinds and their Keystone endpoints are listed in [overview.md](overview.md#the-resource-set).
For the per-field request shapes, read the OAS subsets in `chart/assets/` (e.g.
`chart/assets/project.yaml`).

## `IdentityProject` tags (0.6.0)

`spec.project.tags` is a list of strings stored as Keystone's native project tags
(`POST`/`PATCH /projects`, returned by `GET /projects/{id}`). A `key=value` tag is the string
`key=value`. Keystone's limits are enforced by the generated CRD, so a bad tag is refused at admission
  instead of by a 400 inside the reconcile loop: at most 80 tags, unique, each 1-255 characters matching
  `^[^,/]*$` (no `/`, no `,`). Source: `keystone/resource/schema.py` (`_project_tag_name_properties`,
  `_project_tags_list_properties`), stable/2026.1. The get response schema stays permissive.

- **Drift is exact set equality.** The property is declared `uniqueItems: true`, so the generated CRD
  marks it `x-kubernetes-list-type: set` and rest-dynamic-controller compares it as a set: order does not
  matter, and a tag changed, removed OR added out of band is drift. The update sends the spec's whole list
  (Keystone replaces the list), which restores it exactly. No sort transform is involved.
- **Needs rest-dynamic-controller / oasgen-provider >= 0.62.0** (set-typed arrays, #617 and the
  length check, #76). On an older controller the list is compared positionally and prefix-wise: list tags
  in the order Keystone returns them, and a tag added out of band is not seen as drift.
- Tags in a CR must be unique (the apiserver refuses duplicates).
- A project with no `tags` in the spec is left alone: nothing is sent and nothing is compared.

## `IdentityGroup` and `IdentityGroupRoleAssignment` (0.3.0)

`IdentityGroup` is a flat resource: `spec.name`, `spec.domain` (a domain **name**, resolved to its
id by a lookup) and `spec.description`. Keystone's `{"group": {...}}` envelope is added by the
RestDefinition's `requestTransform` and removed by its `responseTransform`, so it is never part of
the schema. `status.id` and `status.domain_id` are Keystone's. An update never sends the domain:
Keystone refuses to move a group between domains.

`IdentityGroupRoleAssignment` grants one role to one group on one project, all addressed by name
(`project`, `projectDomain`, `group`, `groupDomain`, `role`); lookups resolve the ids for the grant (`PUT`)
and for the search in `GET /role_assignments` that tells whether the role is there. The ids found are kept in the
status, and the revoke (`DELETE`) uses them. The fields can't be changed: delete the resource and create a new one.
Up to 0.6.0 the kind never became `Ready` with current versions of oasgen-provider, although the role was granted.

Both need oasgen-provider 0.58.0 or newer (the chart as a whole needs the minimum in the README), where a path or query parameter supplied by a lookup is no
longer a required spec field (#555).

Measured on GKE against Keystone 2026.1 (`quay.io/airshipit/keystone:2026.1-ubuntu_noble`, OpenStack blueprint 0.3.47), oasgen-provider 0.59.0: a
group created in `Default` by name, a role granted to it on a project (check 204), a description
update applied with exactly one PATCH and no further writes over 200 s, revoke (check 404), and
deletion of the group and project.

