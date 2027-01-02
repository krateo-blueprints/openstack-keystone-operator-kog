---
type: Configuration
title: openstack-keystone-operator-kog — configuration
description: The whole chart values surface — per-resource RestDefinition toggles and the auth-bridge config — typed by values.schema.json, plus the resource disabled by default and why.
resource: oci://ghcr.io/krateo-blueprints/charts/openstack-keystone-operator-kog
tags: [krateo, kog, keystone, values, auth-bridge, restdefinitions]
timestamp: 2026-08-11T00:00:00Z
---

# Configuration

Everything is `chart/values.yaml`, fully typed by `chart/values.schema.json` (the same
schema Krateo derives the Composition input form from). There are two blocks:
`restdefinitions` (which resources to emit) and `authBridge` (how to reach Keystone).

## `restdefinitions` — per-resource toggles

One entry per Keystone resource. Each entry has:

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | see below | Emit this resource's `RestDefinition` (and so its CRD). |
| `resourceGroup` | string | `identity.openstack.krateo.io` | API group for the generated CRD. |
| `resourceKind` | string | `Identity<Res>` | Kind for the generated CRD. |

Defaults per resource:

| Entry | `resourceKind` | `enabled` |
|---|---|---|
| `project` | `IdentityProject` | `true` |
| `user` | `IdentityUser` | `true` |
| `role` | `IdentityRole` | `true` |
| `domain` | `IdentityDomain` | `true` |
| `role_assignment` | `IdentityRoleAssignment` | `true` |
| `group` | `IdentityGroup` | `true` |
| `group_role_assignment` | `IdentityGroupRoleAssignment` | `true` |
| `application_credential` | `IdentityApplicationCredential` | `false` |
| `identity_provider` | `IdentityFederationProvider` | `true` |
| `mapping` | `IdentityMapping` | `true` |
| `federation_protocol` | `IdentityFederationProtocol` | `true` |

Toggle only what you need, e.g. to disable federation:

```yaml
restdefinitions:
  identity_provider:
    enabled: false
  mapping:
    enabled: false
  federation_protocol:
    enabled: false
```

### Disabled-by-default resources

`IdentityGroup` was here until 0.3.0: it is now modelled flat (see [api](api.md)) and on by default.

- **`application_credential` (`IdentityApplicationCredential`) — off.** Keystone lets only the user itself
  create its application credentials, with a token for the project they apply to. So the account the
  auth-bridge signs in with must be the user named in `spec.user_id`. Up to 0.6.0 every create was refused
  with 400, because `user_id` was sent in the body too.

## `authBridge`

The auth-bridge is a stateless Keystone-auth reverse proxy (openstacksdk). The generated
controller's plain-HTTP calls go here; the proxy injects a fresh `X-Auth-Token` and
forwards to the discovered `identity` endpoint. Every key below has a default, so the schema
requires none of them: a Composition may omit `authBridge` entirely (see the 0.3.0 note in
[log](log.md)).

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `true` | Deploy the auth-bridge Deployment/Service/ConfigMap. |
| `replicaCount` | int | `1` | Proxy replica count. |
| `cloudsSecret` | string | `keystone-clouds` | Name of the Secret holding `clouds.yaml` (key `clouds.yaml`), created out-of-band. |
| `openrcSecret` | string | `""` | A Secret of `OS_*` variables (e.g. the OpenStack blueprint's `keystone-keystone-admin`) in the release namespace. When set it replaces `cloudsSecret`: the proxy mounts it and uses openstacksdk's `envvars` cloud. |
| `credentialRetrySeconds` | int | `300` | Seconds before the proxy retries credentials Keystone rejected; until then, or until the Secret changes, requests get 503 without reaching Keystone. |
| `callerToken.required` | boolean | `true` | The bridge can require the caller's token. Only an explicit `false` switches it off. See "The caller's token". |
| `callerToken.secretName` | string | `""` | Secret in the release namespace with the accepted tokens. Empty: `<name of the credentials Secret>-caller-token`. |
| `callerToken.create` | boolean | `true` | Make the Secret with a random value when it isn't there; an existing one is never read or changed. |
| `osCloud` | string | `openstack` | Cloud name inside `clouds.yaml`. |
| `serviceType` | string | `identity` | Catalog service type to proxy. |
| `osInterface` | string | **required, no default** | Catalog interface to discover: `public`, `internal` or `admin`; any other value is refused. `internal` works only where the OpenStack internal endpoints are reachable; use `public` from anywhere else. |
| `upstreamEndpoint` | string | `""` | Override the discovered endpoint, e.g. `http://keystone-api.openstack.svc.cluster.local:5000/v3`. |
| `image.repository` | string | `quay.io/airshipit/openstack-client` | Proxy image (ships the openstacksdk + the proxy script). |
| `image.tag` | string | `2026.1-ubuntu_noble` | Image tag. |
| `image.pullPolicy` | string | `IfNotPresent` | Image pull policy. |
| `service.type` | string | `ClusterIP` | Proxy Service type. |
| `service.port` | int | `8080` | Proxy Service port. |
| `resources` | object | `20m/64Mi` → `500m/256Mi` | Proxy container requests/limits. |
| `podAnnotations` | object | `{}` | Extra pod annotations. |
| `nodeSelector` / `tolerations` / `affinity` | | `{}` / `[]` / `{}` | Standard scheduling. |

**Credential rotation.** Both Secrets are mounted and re-read while the proxy runs: when the
password in them changes (e.g. the OpenStack blueprint rotating the Keystone admin password on
upgrade), the proxy rebuilds its session within the kubelet's Secret sync, about a minute, with no
restart. If Keystone rejects the credentials, the proxy answers 503 with the reason and does **not**
ask Keystone again with the same credentials until `credentialRetrySeconds` passes: retrying a stale
password on every request is what locks a Keystone account.

**The caller's token.** The bridge can require the caller's token, and does by default: it answers only requests that carry
an accepted token as `Authorization: Bearer`; anything else gets 401 and does not reach OpenStack. Only the readiness probe
is exempt. The generated controllers send the token of their Configuration's `tokenRef`, so point the `tokenRef` of every
Configuration of this provider at the same Secret:

```yaml
spec:
  authentication:
    bearer:
      tokenRef:
        name: <credentials Secret>-caller-token
        namespace: <release namespace>
        key: token
```

`helm get notes` prints it with the real names. The credentials Secret is `openrcSecret` when set, else `cloudsSecret`. Providers in one
namespace that use the same credentials Secret share one token. Set `authBridge.callerToken.secretName` for a name you choose.

- **Who makes the Secret.** By default a Job of the chart, once, with a random value. A Secret that exists stays as it is
  through every upgrade, also one you made yourself, and charts installed at the same moment with the same name share the one
  that was made first. The value is in no rendered manifest, no values and no Helm record, and `helm template` prints the same
  text every time. The Secret belongs to no release and stays after an uninstall, also
  of the chart that made it, because other providers may use it; delete it when none does. With `authBridge.callerToken.create: false` you make it: a random value
  of at least 32 characters under the key `token`.
- **A Secret made by hand, with `create: true`.** Use the derived name, in the release's namespace; it needs no label or
  annotation. The Job then logs `exists and stays as it is` and succeeds, whatever the Secret holds, so its success says nothing about
  the value. If the value is empty or shorter than 32 characters, the bridge refuses everybody and logs `key token has fewer than 32
  characters and is not accepted`. Correct the Secret: the bridge follows without a restart. A line break at the end does no
  harm. Don't give the Secret an owner that may be deleted, or it goes too. If it's lost, the Job makes a new one only when it
  runs again: with a new chart version or a change under `authBridge`, not with an identical upgrade.
- **What that Job may do.** Its ServiceAccount has a Role with `create` on Secrets in the release's namespace: it can't read,
  change or delete one, and has no right in another namespace. Mind this where several parties share the namespace. The Job runs
  only during an install or an upgrade; the ServiceAccount and the Role stay until the chart is uninstalled. `create: false`
  renders none of the three.
- **No Secret, or no usable token in it:** the bridge runs and refuses every caller with 401. Its log says so: `caller tokens in
  /etc/caller-token: 0 accepted: every caller is refused`. If the Job could not make the Secret, the Job is `Failed` and its log
  names the answer of the API server. Tokens of fewer than 32 characters are not accepted; the log names the key, never the value.
- **Changing the token without a gap.** Every key of the Secret is an accepted token, and the Secret is re-read while the
  bridge runs. Add the new token under a second key, wait until the bridge has it, point `tokenRef` at that key, then remove
  the old key. **A key you forget stays valid**: the old token works until its key is removed. The bridge follows a change of the
  Secret within the kubelet's sync, about a minute and at most two and a half with the kubelet's defaults; its log then says how
  many tokens are accepted.
- **Who can call the bridge.** Whoever can read Secrets in the provider's namespace can call the bridge. Keep that right to those who
  need it. When somebody who had it leaves, change the token and the password in the clouds Secret: the token alone isn't enough.
- **Switching it off.** Only `authBridge.callerToken.required: false` does.

**Upgrading from a release without the caller's token.** Without a gap, before the upgrade:

1. Update oasgen-provider to 1.18.0 or newer.
2. Make the Secret `<credentials Secret>-caller-token` in the release's namespace, with a random value of at least 32 characters
   under the key `token`.
3. Point the `tokenRef` of every Configuration at it and wait until the resources are Ready.
4. Upgrade. The new bridge starts with that Secret. With a name of your own, set `authBridge.callerToken.secretName` in the same upgrade.

Or upgrade first and then point every `tokenRef` at the Secret the chart made. In between the bridge answers 401: resources
are no longer Ready and their conditions name the 401, nothing in OpenStack changes, and they go on by themselves once the token is right.
That goes for objects made in the meantime too: a 401 from the bridge means that nothing was created, and the create is sent again.

**Health.** `GET /_bridge/ready` is the readiness probe: 200 once the proxy serves, whatever Keystone
thinks of the credentials, so the Service keeps its endpoints and an identity failure is reported as
one (a 503 naming the rejected credentials) rather than as "connection refused". `GET /_bridge/auth`
answers 200 when the current credentials yield a token and 503 when they do not, with
`{state, error, credentials}` (a fingerprint prefix, never the secret).

Supply `clouds.yaml` out-of-band (it is never templated by the chart):

```bash
kubectl -n krateo-system create secret generic keystone-clouds --from-file=clouds.yaml=clouds.yaml
```

## Top-level

| Key | Type | Default | Effect |
|---|---|---|---|
| `serviceAccount.create` | bool | `false` | Create a ServiceAccount for the auth-bridge. |
| `serviceAccount.name` | string | `""` | Use an existing ServiceAccount name. |
| `nameOverride` | string | `""` | Override the chart name in resource names. |
| `fullnameOverride` | string | `""` | Override the fully-qualified name. |
