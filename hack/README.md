# hack/

CI gates and helpers. `.github/workflows/lint.yaml` runs the gating ones on every pull request.

## validate-findby-identifiers.py

This gate refuses a findby that cannot match or cannot run. It also reports, for every kind with a
create and a get addressable from required spec fields, whether that get can tell
"not yet created" from "created". If it can't, the create never runs. Its assumptions are in the
script's docstring; the repository's minimum oasgen-provider is read from the top-level README.

A declaration counts as evidence only when rest-dynamic-controller **acts** on it. Each one, with the
code that consumes it (oasgen-provider tag 0.80.0, `go/rest-dynamic-controller` unless noted; the
standalone rest-dynamic-controller repository stops at 0.20.0):

| Declaration on the get verb | Verdict | Consumed at |
|---|---|---|
| `notFoundBody` | passes (functional) | `internal/controllers/restResources.go:663`, helpers `existence.go:139-150`; declared in oasgen-provider `apis/restdefinitions/v1alpha1/types.go:777` |
| `notFoundCodes` | passes (functional) | `internal/tools/client/restclient.go:371-376`, which remaps to a not-found error; declared in `types.go:764` |
| a `404` in the OAS responses | **not evidence** | absence comes from the wire status, `internal/tools/client/validators.go:148-150`. Declared responses only build the 2xx success set (`clienttools.go:75-88`, `restclient.go:389,399`) |
| `tolerateCodes` with 404 | **WARNING** | `restclient.go:381-383` turns it into an empty success, read as exists and up to date (`restResources.go:681-700`), so a deletion is masked |
| annotation `kog.openstack.krateo.io/get-absent-evidence` | passes as **asserted, with evidence**; an empty value is refused | the gate itself, which reads the vendor citation you write there |

### What the evidence annotation is, and is not

`get-absent-evidence` is **an author's citation**. The gate checks that it is present and well formed,
never that it is true, and it can go stale when the vendor refactors. So:
- **Name the tag** the citation was read at, such as `keystone stable/2026.1 keystone/api/projects.py
  L396-417`, so it can be re-checked. A value with no tag-shaped token (a `stable/<series>`, a version
  like `2026.1` or `29.1.1`, or a commit hash) is refused.
- **Re-verification is a periodic human or scheduled task**, never a network fetch inside the gate. A
  gate that fetched vendor source would fail closed on a network blip, and pass on a 404 page.

### The oasgen-provider minimum: one floor, optional exclusions

The top-level README holds exactly one declaration:

    oasgen-provider >= X.Y.Z [except A.B.C, D.E.F]

- **The floor is a floor:** any version at or above it is supported, never an equality, so a repository
  pinned to exactly one version keeps being screened when its pin moves. The floor must be at least
  0.52.0 (oasgen-provider #421), the version the reachability verdicts assume.
- **`except` lists versions inside the range that are known broken for this repository.** For example,
  nova-kog's apiKey documents break on 0.53.0 and 0.54.0, so its honest declaration is
  `oasgen-provider >= 0.52.0 except 0.53.0, 0.54.0`. The exclusions don't change the reachability
  verdicts, since every allowed version is still at least 0.52.0. The gate prints them.
- **Refused:** no declaration, more than one, a floor below 0.52.0, an exclusion at or below the floor
  (it excludes nothing), and a duplicate exclusion.

## Other gates

- `check-schema-required.py`: no `required` key in values.schema.json that values.yaml defaults.
- `check-schema-declares-values.py`: every key of values.yaml is declared in values.schema.json.
- `check-restdefinition-fields.py`: no RestDefinition has a field the CRD of the minimum oasgen-provider does not
  declare; the API server would drop it without an error. Raising the minimum needs a new
  `restdefinition-fields-<version>.json` (see the script). `--files` checks another repository's files.
- `check-resolver-shape.py`: resolvers that lose their value silently.
- `test-user-owner-lookup.py`: `IdentityUser` finds again only the user it created.
- `validate-identity-provider-update.py`: the update of an `IdentityFederationProvider` never names a domain, which Keystone refuses,
  and the cluster refuses a changed `domain_id`. Plants its own faults.
- `validate-example-versions.py`: run by `release-preflight`: the example Composition names the version being released.
  `test-validate-example-versions.py` tests it.
- `validate-user-password-ref.py`: `IdentityUser` reads its password from the Secret on create and update, beside the object's
  mark and the user's id. Plants its own faults.
- `validate-caller-token.py`: the caller's token is required unless an explicit `false` switches it off, its Secret is made without a value
  in the render, by a Job that may only create. Plants its own faults.
- `test-auth-bridge.py`: the auth-bridge against a fake Keystone.
- `validate-docs-no-published-credentials.py`: no OpenStack-Helm published password in the docs.

## release-version.sh and validate-prerelease-channel.py

`release-version.sh` is the one place that decides the two version shapes: a release `X.Y.Z` (a tag, published to
GHCR and the Marketplace index by `release-tag.yaml`) and a pre-release `X.Y.Z-main.g<sha7>` or
`X.Y.Z-dev.g<sha7>` (published to GHCR only by `prerelease.yaml`). `derive` prints the pre-release version of a
commit: the base is the next patch after the newest release tag unless given, and whether the commit is on
`origin/main` is measured, never assumed. `validate-prerelease-channel.py` is the gate: it checks that
`prerelease.yaml` can write neither the index, a release nor a tag, runs the version table and `derive` in a
throwaway repository, and proves each check on mutated copies of the script and the workflow. Adapted from
openstack-cinder-provider-kog.
