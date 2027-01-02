#!/usr/bin/env python3
"""Screen every RestDefinition resolver for the four shapes that fail SILENTLY.

WHY A SCREEN AND NOT A TEST. Each defect below produces a request that is accepted by the
cluster, accepted by the vendor, and reported Ready -- while the value the author declared
never reaches the API, or reaches it and is then deleted. None of them raises on any path,
so nothing short of reading the assembled request body distinguishes a working definition
from a broken one. A declaration-shape screen is the only instrument that runs in CI.

THE PREDICATES, and what measured each one:

  A0  RESOLVER IN THE OLDER LIST -- the entry sits under `requestFieldMapping`. That list's entries have no
      `resolver` field in the CRD, so the API server removes it and keeps the rest of the entry. The
      Secret is never read, and the pointer itself goes out in the body. This screen read both lists as
      equal, and its own good example used the older one, so 0.6.0 passed with exactly this fault.
      hack/check-restdefinition-fields.py refuses ANY field the CRD drops; this names the one that matters here.

  A1  ALIASED POINTER -- inCustomResource normalizes onto inBody.
      stripResolverSources (rest-dynamic-controller internal/tools/client/builder/builder.go,
      step 6 of BuildCallConfig) removes inCustomResource from the assembled body for EVERY
      entry carrying a resolver, UNCONDITIONALLY: it strips because the entry has a resolver,
      never because the resolver produced a value. So when the two paths name the same place,
      the resolved value is written and then deleted. Nothing errors; the field is simply
      absent from the request.

      THE COMPARISON IS NORMALIZED, NOT SYNTACTIC, and that is the whole difficulty: rdc
      chains TrimPrefix("spec.") then TrimPrefix("status.") before parsing, so
      `spec.driver_info.password` and `driver_info.password` are DIFFERENT STRINGS that
      collide at runtime. A screen comparing them literally reports clean on the exact shape
      that bites. The normalization here mirrors the chained trim rather than guessing at
      intent -- `spec.status.x` -> `x` is not obviously correct, it is just what the runtime
      does, and a screen that disagrees with the runtime on any input is worse than none.

  A2  GUARD READS ELSEWHERE -- `when.customResourceFieldPresent` differs from the resolver's
      own nameFromCustomResource. The guard can then be FALSE while the pointer exists, which
      skips the mapping with no error: the request goes out without the resolved value. The
      failure is in the silent direction, so only the shape can catch it.

  A3  POINTER STRIPPED OUT OF A SEPARATE CONTAINER -- reported, not failed. Where the stripped
      pointer's container is one the vendor echoes back, the remote copy returns EMPTY while
      spec still carries the pointer; rdc reads that as drift and issues five vendor writes
      before latching Ready=False / DriftNotConverging (measured 2026-11-14 against
      oasgen-provider 0.61.0, three arms one variable). Sharing a container with inBody
      forecloses it: applyFieldMapping writes inBody before the strip runs, so the container
      already holds the destination key and cannot be emptied.

      THIS ONE IS A WARNING BECAUSE THE PREDICATE IS INCOMPLETE HERE. Whether the drift fires
      depends on the vendor's RESPONSE schema, which this script does not resolve. Failing on
      container-difference alone would refuse definitions that are fine because the vendor
      never echoes the container. The remedy it names -- omit inCustomResource, which is
      optional and skips the strip -- is always available and costs nothing.

OUTCOMES ARE THREE, NOT TWO. A sweep that finds no resolver at all is not a pass: it is a
VOID, and it is reported as one. The self-test runs BEFORE the sweep, because a check whose
own positive control runs afterwards can still print PASS on a run that never proved it can
fail.
"""

import os
import re
import sys

try:
    import yaml
except ImportError:
    sys.stderr.write("PRECHECK FAILED: PyYAML is not importable\n")
    sys.exit(2)

TEMPLATE_EXPR = re.compile(r"\{\{[^}]*\}\}")


def sanitize(text):
    """Make a Helm-templated manifest parseable. The expressions are never paths we read.

    TWO CASES, and collapsing them is what broke the first version. A line that is NOTHING but
    a template expression is control flow (`{{- if ... }}`, `{{- end }}`) or an injected block
    (`{{- include ... | nindent 4 }}`); substituting a scalar there leaves a bare word above a
    mapping and the whole document fails to parse -- every kind at once, which the VOID outcome
    correctly refused to call a pass. Those lines are dropped. An expression INSIDE a value is
    replaced, because the key still matters even though the value does not.
    """
    out = []
    for line in text.splitlines():
        stripped = TEMPLATE_EXPR.sub("", line)
        if line.strip() and not stripped.strip():
            continue                      # whole-line expression: control flow or an injected block
        out.append(TEMPLATE_EXPR.sub("TPL", line))
    return "\n".join(out)


def normalize(path):
    """Mirror rdc's chained TrimPrefix("spec.") then TrimPrefix("status."), then split.

    Chained, not either/or: that is what the runtime does, so `spec.status.x` yields `x`.
    """
    for prefix in ("spec.", "status."):
        if path.startswith(prefix):
            path = path[len(prefix):]
    return [seg for seg in path.split(".") if seg != ""]


def request_destination(entry):
    """The request-direction destination of a mapping entry, if it has one."""
    for key in ("inBody", "inPath", "inQuery"):
        if entry.get(key):
            return key, entry[key]
    return None, None


def findings_for_entry(kind, action, entry):
    """Return (code, locator, message, is_error) for one fieldMapping entry."""
    out = []
    resolver = entry.get("resolver") or {}
    if not resolver:
        return out

    icr = entry.get("inCustomResource") or ""
    dest_kind, dest = request_destination(entry)
    if not dest:
        return out

    icr_segs = normalize(icr) if icr else []
    dest_segs = normalize(dest)

    if icr and icr_segs == dest_segs:
        out.append((
            "A1", "%s/%s %s" % (kind, action, dest),
            "ALIASED POINTER: inCustomResource `%s` normalizes to the same path as %s `%s`. "
            "stripResolverSources deletes it from the body right after the resolver writes it, "
            "unconditionally, so the value never reaches the API and nothing errors. Point "
            "inCustomResource at the pointer OBJECT -- the {name,key} parent -- which is "
            "CR-domain plumbing meant to be stripped, not the destination." % (icr, dest_kind, dest),
            True))

    secret_ref = resolver.get("secretRef") or {}
    name_from = secret_ref.get("nameFromCustomResource") or ""
    guard = (resolver.get("when") or {}).get("customResourceFieldPresent") or ""
    if guard and name_from and normalize(guard) != normalize(name_from):
        out.append((
            "A2", "%s/%s guard" % (kind, action),
            "GUARD READS ELSEWHERE: `when` tests `%s` but the resolver reads its Secret name "
            "from `%s`. The guard can be false while the pointer exists, skipping the mapping "
            "with no error -- the request then goes out without the resolved value. Guard the "
            "path the resolver actually reads." % (guard, name_from),
            True))

    if icr and icr_segs and icr_segs[:-1] != dest_segs[:-1]:
        out.append((
            "A3", "%s/%s %s" % (kind, action, icr),
            "POINTER IN A SEPARATE CONTAINER: `%s` is stripped from the request while %s `%s` "
            "sits under a different parent. If the vendor echoes `%s` back, the remote copy "
            "returns empty against a spec that still carries the pointer -- non-converging "
            "drift, measured as five vendor writes then Ready=False/DriftNotConverging. Either "
            "move the pointer under `%s`, or omit inCustomResource (it is optional, and omitting "
            "it skips the strip so the pointer rides through harmlessly)."
            % (icr, dest_kind, dest, ".".join(icr_segs[:-1]) or icr_segs[0],
               ".".join(dest_segs[:-1]) or "the body root"),
            False))

    return out


def evaluate(doc, label=None):
    """All findings for one parsed RestDefinition document. Returns (findings, resolver_count).

    `label` names the kind when the manifest's own `kind:` is a Helm expression, which in this
    chart it always is (`kind: {{ .Values.restdefinitions.<x>.resourceKind }}` sanitizes to TPL).
    Without it every finding reads `TPL/create` and the author has to open each file to learn
    which kind was flagged -- a locator that does not locate.
    """
    findings = []
    count = 0
    if not isinstance(doc, dict):
        return findings, count
    resource = ((doc.get("spec") or {}).get("resource") or {})
    kind = resource.get("kind") or doc.get("metadata", {}).get("name") or "?"
    if kind in ("TPL", "?", "") or "TPL" in str(kind):
        kind = label or kind
    for verb in resource.get("verbsDescription") or []:
        if not isinstance(verb, dict):
            continue
        action = verb.get("action") or "?"
        for key in ("requestFieldMapping", "fieldMapping"):
            for entry in verb.get(key) or []:
                if not isinstance(entry, dict):
                    continue
                if entry.get("resolver"):
                    count += 1
                    if key == "requestFieldMapping":
                        findings.append((
                            "A0", "%s/%s %s" % (kind, action, request_destination(entry)[1]),
                            "RESOLVER IN requestFieldMapping: the CRD has no `resolver` there, so the API "
                            "server drops it and the value is never resolved. Move the entry to `fieldMapping`.",
                            True))
                findings.extend(findings_for_entry(kind, action, entry))
    return findings, count


# ---------------------------------------------------------------------------
# Self-test. Runs FIRST. The positive controls are HISTORICAL bad states, not
# constructed ones: both A1 and A2 fixtures are the shapes that actually shipped
# and were caught on a cluster.
# ---------------------------------------------------------------------------

def _doc(mapping, key="fieldMapping"):
    return {"spec": {"resource": {"kind": "Thing", "verbsDescription": [
        {"action": "create", key: mapping}]}}}


_CLEAN = _doc([{
    "inBody": "driver_info.redfish_password",
    "inCustomResource": "spec.extra.bmc_secret",
    "resolver": {"type": "secretRef",
                 "secretRef": {"nameFromCustomResource": "spec.extra.bmc_secret.name",
                               "keyFromCustomResource": "spec.extra.bmc_secret.key"},
                 "when": {"customResourceFieldPresent": "spec.extra.bmc_secret.name"}}}])

# What 0.6.0 shipped: the same correct entry, in the list whose entries have no `resolver`.
_OLDER_LIST = _doc(_CLEAN["spec"]["resource"]["verbsDescription"][0]["fieldMapping"], "requestFieldMapping")

_ALIASED = _doc([{
    "inBody": "driver_info.redfish_password",
    "inCustomResource": "spec.driver_info.redfish_password",
    "resolver": {"type": "secretRef",
                 "secretRef": {"nameFromCustomResource": "spec.extra.bmc_secret.name",
                               "keyFromCustomResource": "spec.extra.bmc_secret.key"},
                 "when": {"customResourceFieldPresent": "spec.extra.bmc_secret.name"}}}])

_GUARD_ELSEWHERE = _doc([{
    "inBody": "driver_info.redfish_password",
    "inCustomResource": "spec.extra.bmc_secret",
    "resolver": {"type": "secretRef",
                 "secretRef": {"nameFromCustomResource": "spec.extra.bmc_secret.name",
                               "keyFromCustomResource": "spec.extra.bmc_secret.key"},
                 "when": {"customResourceFieldPresent": "spec.extra.bmc_secret.key"}}}])

_NO_RESOLVER = _doc([{"inBody": "name", "inCustomResource": "spec.name"}])


def self_test():
    failures = []

    clean, n_clean = evaluate(_CLEAN)
    if [f for f in clean if f[3]]:
        failures.append("NEGATIVE CONTROL FAILED: the known-good pointer shape produced %r" % (clean,))
    if n_clean != 1:
        failures.append("NEGATIVE CONTROL FAILED: resolver not counted (%d)" % n_clean)

    older, _ = evaluate(_OLDER_LIST)
    if [f[0] for f in older if f[3]] != ["A0"]:
        failures.append("POSITIVE CONTROL A0 FAILED: a resolver in requestFieldMapping gave %r" % (older,))

    aliased, _ = evaluate(_ALIASED)
    if not [f for f in aliased if f[0] == "A1"]:
        failures.append("POSITIVE CONTROL A1 FAILED: the aliased shape was not flagged")

    guard, _ = evaluate(_GUARD_ELSEWHERE)
    if not [f for f in guard if f[0] == "A2"]:
        failures.append("POSITIVE CONTROL A2 FAILED: a guard reading elsewhere was not flagged")

    # A1 must be normalization-sensitive: the two paths differ as STRINGS and must still collide.
    if normalize("spec.driver_info.redfish_password") != normalize("driver_info.redfish_password"):
        failures.append("POSITIVE CONTROL A1b FAILED: normalization does not collapse the spec. prefix")

    plain, n_plain = evaluate(_NO_RESOLVER)
    if plain or n_plain:
        failures.append("SCOPE CONTROL FAILED: a mapping with no resolver produced %r" % (plain,))

    return failures


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    print("== self-test (runs before the sweep, so a PASS below cannot be vacuous) ==")
    failures = self_test()
    for f in failures:
        print("  %s" % f)
    if failures:
        print("SELF-TEST FAILED -- the screen is not trustworthy, so the sweep is not reported.")
        return 2
    print("  ok: clean shape silent, A0 flagged, A1 flagged, A2 flagged, normalization collapses the prefix,"
          " non-resolver mappings out of scope")

    paths = []
    for dirpath, _dirnames, filenames in os.walk(os.path.join(root, "helm")):
        for name in filenames:
            if name.startswith("rd-") and name.endswith((".yaml", ".yml")):
                paths.append(os.path.join(dirpath, name))
    paths.sort()

    if not paths:
        print("VOID: no rd-*.yaml under helm/ -- the sweep had nothing to read, which is not a pass.")
        return 2

    errors = []
    warnings = []
    resolvers = 0
    unreadable = []
    for path in paths:
        rel = os.path.relpath(path, root)
        try:
            with open(path) as handle:
                doc = yaml.safe_load(sanitize(handle.read()))
        except Exception as exc:                      # noqa: BLE001 -- reported, never swallowed
            unreadable.append("%s: %s" % (rel, exc))
            continue
        # Label from the filename: rd-application-credential.yaml -> application-credential
        label = os.path.basename(path)
        if label.startswith("rd-"):
            label = label[3:]
        label = label.rsplit(".", 1)[0]
        found, count = evaluate(doc, label=label)
        resolvers += count
        for item in found:
            code, locator, message, is_error = item
            (errors if is_error else warnings).append("[%s] %s (%s)\n    %s" % (code, locator, rel, message))

    print("\n== sweep: %d RestDefinition file(s), %d resolver entr(ies) ==" % (len(paths), resolvers))

    if unreadable:
        print("\nUNREADABLE (reported, not skipped silently):")
        for item in unreadable:
            print("  %s" % item)

    for item in warnings:
        print("\nWARNING %s" % item)
    for item in errors:
        print("\nERROR %s" % item)

    if unreadable:
        print("\nVOID: at least one file could not be parsed, so the sweep did not cover every kind.")
        return 2
    if errors:
        print("\nFAIL: %d silent-failure shape(s) found." % len(errors))
        return 1
    if resolvers == 0:
        print("\nVOID: no resolver entries exist, so this run screened nothing. Not a pass.")
        return 2
    print("\nPASS: %d resolver entr(ies) screened, %d warning(s)." % (resolvers, len(warnings)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
