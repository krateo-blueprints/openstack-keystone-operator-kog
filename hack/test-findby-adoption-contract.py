#!/usr/bin/env python3
"""Adoption contract for the IdentityDomain and IdentityProject findby verbs.

WHY THIS EXISTS. hack/validate-findby-identifiers.py proves an identifier CAN match. It does not
prove the right object is adopted. These two kinds adopt by NAME, and a Keystone project name is
unique only WITHIN a domain, so "can match" and "matches the one you meant" are different claims.
This test covers the second one.

WHAT IS AND IS NOT TESTED HERE. The runtime behaviour -- rest-dynamic-controller listing a real
Keystone, adopting instead of creating, and recovering when a create answer is lost -- is NOT tested
in this repository: there is no rdc and no Keystone in CI. It is tested against a real Keystone in
acmp's child-sso-federation #38, case (f). What is tested here is the DECLARATION that runtime
behaviour depends on, plus the matching arithmetic, using a matcher modelled on rdc:
normalizeItems -> NormalizeResponseBody -> isItemMatch (4371d7e, first tagged 0.25.0).

ASSERTED, for the rendered chart:
  1. Both kinds declare a findby, and it reads items from the documented list path.
  2. Each declares a RESPONSE mapping for the name identifier. This is load-bearing, not tidiness:
     normalizeItems is a NO-OP when a findby declares no response mappings, so the enveloped
     identifier (domain.name / project.name) is simply absent from a flat list item, nothing
     matches, and rdc acts on a no-match by CREATING -- the duplicate-create bug.
  3. Each declares a response mapping populating status.<envelope>.id, because get, update and
     delete all take {id} from there: without it an adopted object matches and is then unmanageable.
  4. IdentityProject's findby filters on domain_id as well as name, and its list item declares
     domain_id. THE NEGATIVE CONTROL: with name alone, a page holding a same-named project from
     another domain matches twice, so the query filter -- not the identifier comparison -- is what
     prevents adopting a project in the wrong domain.
  5. IdentityDomain needs no domain filter (Keystone domain names are globally unique), and this is
     asserted as a DIFFERENCE from project, so the two kinds cannot both pass trivially.

Every detector is exercised against a deliberately broken fixture first (SELF-CHECK below): a test
whose detectors cannot fire reports a pass for a chart it never really read.
Exit 0 = all green.
"""
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import yaml

CHART = os.environ.get("CHART_DIR", "helm/openstack-keystone-operator-kog")
# oasgen-provider #1296 ("a read path never resolves its lookups") is fixed from this version.
READS_RESOLVE_FROM = (1, 16, 0)


def declared_minimum():
    """The minimum oasgen-provider in README.md, the one place it is stated."""
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "README.md")) as f:
        m = re.search(r"oasgen-provider\s*>=\s*(\d+)\.(\d+)\.(\d+)", f.read())
    if not m:
        sys.exit("VOID: README.md states no minimum oasgen-provider")
    return tuple(int(x) for x in m.groups())


def render(chart_dir):
    """helm rejects the CHART_VERSION placeholder, so render a stamped copy (same as the findby gate)."""
    if not shutil.which("helm"):
        sys.exit("VOID: helm is not installed, so nothing was rendered -- this is not a pass")
    tmp = tempfile.mkdtemp()
    try:
        dst = os.path.join(tmp, "c")
        shutil.copytree(chart_dir, dst)
        p = os.path.join(dst, "Chart.yaml")
        s = open(p).read()
        open(p, "w").write(re.sub(r"^version:\s*CHART_VERSION\s*$", "version: 0.0.0-test", s, flags=re.M))
        r = subprocess.run(["helm", "template", "release", dst, "--set", "authBridge.osInterface=public"], capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit("VOID: helm template failed, so nothing was checked:\n" + r.stderr[:2000])
        return [d for d in yaml.safe_load_all(r.stdout) if d]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def restdefs(docs):
    out = {}
    for d in docs:
        if d.get("kind") == "RestDefinition":
            out[(d.get("spec", {}).get("resource", {}) or {}).get("kind")] = d["spec"]["resource"]
    return out


def resolver_only_read_params(res):
    """Resolver-backed parameters on READ verbs, which rdc does not resolve (#1296).

    Reads `verbsDescription` ONLY -- never `dependentLookups`. A dependent lookup builds its own
    request through runDependentLookups; a verb's parameters go through BuildCallConfig with its
    fieldMapping, and #1296 is the second only. Returns (action, location, parameter, path) tuples.
    """
    out = []
    for v in res.get("verbsDescription", []) or []:
        if v.get("action") not in ("get", "findby"):
            continue
        sources = {}
        for m in v.get("fieldMapping", []) or []:
            loc = next((k for k in ("inPath", "inQuery") if m.get(k)), None)
            if not loc:
                continue
            sources.setdefault((loc, m[loc]), set()).add(
                "resolver" if m.get("resolver") else "spec")
        for (loc, param), src in sorted(sources.items()):
            if src == {"resolver"}:
                out.append((v.get("action"), loc, param, v.get("path")))
    return out


def findby(res):
    for v in res.get("verbsDescription", []) or []:
        if v.get("action") == "findby":
            return v
    return None


def set_nested(obj, path, value):
    """pathparsing.SetNestedField: creates intermediate maps, which is what materialises
    `domain.name` inside an item that arrived flat."""
    parts, cur = path.split("."), obj
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


def get_nested(obj, path):
    cur = obj
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def normalize(item, verb):
    """rdc normalizeItems: deep-copy, then apply the findby's OWN response mappings, stripping a
    leading spec./status. from the destination. A no-op when none are declared. A responseTransform
    runs first and replaces the item."""
    out = copy.deepcopy(item)
    program = (verb.get("responseTransform") or {}).get("inline")
    if program:
        r = subprocess.run(["jq", "-c", program], input=json.dumps(item), capture_output=True, text=True)
        if r.returncode:
            raise SystemExit("FAIL: the responseTransform does not run: " + r.stderr[:300])
        out = item = json.loads(r.stdout)
    for m in verb.get("fieldMapping", []) or []:
        if m.get("inResponse") and m.get("inCustomResource"):
            dest = re.sub(r"^(spec|status)\.", "", m["inCustomResource"])
            src = get_nested(item, m["inResponse"])
            if src is not None:
                set_nested(out, dest, src)
    return out


def matches(item, cr_spec, identifiers, policy="OR"):
    """isItemMatch/isInResource: compare the identifier path in the normalised item against the
    SAME path in the CR's spec. An identifier absent from either side counts as not-a-match."""
    hits = []
    for ident in identifiers:
        a, b = get_nested(item, ident), get_nested(cr_spec, ident)
        if a is not None and b is not None and a == b:
            hits.append(ident)
    return (len(hits) == len(identifiers)) if policy.upper() == "AND" else bool(hits)


def query_params(verb):
    return {m["inQuery"] for m in ((verb or {}).get("fieldMapping") or []) if m.get("inQuery")}


def response_dests(verb):
    return {re.sub(r"^(spec|status)\.", "", m["inCustomResource"])
            for m in (verb.get("fieldMapping") or [])
            if m.get("inResponse") and m.get("inCustomResource")}


# --------------------------------------------------------------------------- fixtures
# A page as Keystone returns it: FLAT items. The envelope exists only in the CR.
WANTED = {"id": "p-wanted", "name": "payments", "domain_id": "d-team-a"}
DECOY = {"id": "p-decoy", "name": "payments", "domain_id": "d-team-b"}
CR_PROJECT = {"project": {"name": "payments", "domain_id": "d-team-a"}}
CR_DOMAIN = {"domain": {"name": "team-a"}}
DOMAIN_ITEM = {"id": "d-team-a", "name": "team-a"}


# One entry of GET /v3/role_assignments?include_names (keystone/api/role_assignments.py _format_entity).
GRANT = {"scope": {"project": {"id": "p1", "name": "payments", "domain": {"id": "d1", "name": "team-a"}}},
         "group": {"id": "g1", "name": "admins", "domain": {"id": "d1", "name": "team-a"}},
         "role": {"id": "r1", "name": "member"}, "links": {"assignment": "http://k/v3/x"}}
CR_GRANT = {"project": "payments", "projectDomain": "team-a", "group": "admins", "groupDomain": "team-a",
            "role": "member"}


def grant_problems(res):
    """A role for a group gives people rights: it must be found again exactly, and revoked by the recorded ids."""
    if res is None:
        return ["IdentityGroupRoleAssignment is not rendered, so its contract was not checked"]
    out, verb = [], findby(res) or {}
    if {re.sub(r'^\["|"\]$', "", q) for q in query_params(verb)} != {"scope.project.id", "group.id", "role.id"}:
        out.append("the search is not filtered by project, group and role: %s" % sorted(query_params(verb)))
    static = {q["name"]: q["value"] for q in verb.get("queries") or []}
    if static.get("include_names") in (None, "0"):
        out.append("the search does not ask for names, which the identifiers are compared with")
    if static.get("scope.OS-INHERIT:inherited_to") in (None, "projects"):
        out.append("the search also returns inherited roles, which are not this grant")
    if (verb.get("identifiersMatchPolicy") or "OR").upper() != "AND":
        out.append("one equal name is enough to match (identifiersMatchPolicy is not AND)")
    ids, item = res.get("identifiers") or [], normalize(GRANT, verb)
    if not matches(item, CR_GRANT, ids, "AND"):
        out.append("the grant itself is not recognised")
    for field in CR_GRANT:
        if matches(item, dict(CR_GRANT, **{field: "another"}), ids, "AND"):
            out.append("a grant with another %s is taken for this one" % field)
    if {k: item.get(k) for k in ("project_id", "group_id", "role_id")} != {"project_id": "p1", "group_id": "g1", "role_id": "r1"}:
        out.append("the ids of the grant do not reach the status")
    make, again = ({k: v for k, v in verb.items() if k != "action"} for verb in (
        next((v for v in res.get("verbsDescription") or [] if v.get("action") == a), {}) for a in ("create", "update")))
    if not make or make != again:
        out.append("there is no update that repeats the create, so an object whose role is there already never gets Ready")
    dele = next((v for v in res.get("verbsDescription") or [] if v.get("action") == "delete"), {})
    for par in path_params(dele.get("path", "")) or ["?"]:
        src = [m.get("inCustomResource") or ((m["resolver"].get("dependentLookup") or {}).get("when") or {}).get(
            "customResourceFieldAbsent", "lookup without guard") for m in dele.get("fieldMapping") or [] if m.get("inPath") == par]
        if src != ["status." + par, "status." + par]:
            out.append("the delete does not take %s from the status first and from a lookup only without it: %s" % (par, src))
    return ["IdentityGroupRoleAssignment: " + x for x in out]


def path_params(path):
    return re.findall(r"{([^}]+)}", path)


def self_check():
    """Every detector must fire on a broken fixture, or this file is decoration."""
    fails = []
    ids = ["project.id", "project.name"]

    # normalize() must be a NO-OP without response mappings -> nothing matches -> rdc would CREATE.
    bare = {"action": "findby", "fieldMapping": [{"inQuery": "name", "inCustomResource": "spec.project.name"}]}
    if matches(normalize(WANTED, bare), CR_PROJECT, ids):
        fails.append("self-check: a findby with NO response mapping matched; the no-op normalisation is not modelled")

    # With the mapping it must match.
    mapped = {"action": "findby", "fieldMapping": [
        {"inResponse": "name", "inCustomResource": "spec.project.name"},
        {"inResponse": "id", "inCustomResource": "status.project.id"}]}
    if not matches(normalize(WANTED, mapped), CR_PROJECT, ids):
        fails.append("self-check: the wanted project did not match WITH the response mapping")

    # THE NEGATIVE CONTROL, as arithmetic: name-only matching cannot tell the decoy apart.
    if not matches(normalize(DECOY, mapped), CR_PROJECT, ids):
        fails.append("self-check: the same-named project in another domain did NOT match on name, so "
                     "the domain_id query filter would not be load-bearing and claim 4 proves nothing")

    # ...and it IS told apart once domain_id takes part, which is what the server-side filter buys.
    if matches(normalize(DECOY, mapped), CR_PROJECT, ids + ["project.domain_id"], policy="AND"):
        fails.append("self-check: the decoy still matched with domain_id compared under AND")

    # A response mapping to the wrong destination must not rescue an identifier.
    wrong = {"action": "findby", "fieldMapping": [{"inResponse": "name", "inCustomResource": "spec.project.title"}]}
    if matches(normalize(WANTED, wrong), CR_PROJECT, ids):
        fails.append("self-check: a mapping to the wrong destination still matched")
    return fails


def main():
    fails = list(self_check())
    if fails:
        print("SELF-CHECK FAILED -- the detectors below cannot be trusted:")
        for f in fails:
            print("  -", f)
        sys.exit(1)
    # Control for the scope boundary: a kind whose dependentLookup query omits a filter, while its
    # verbs are clean, must come back CLEAN -- that is another function's defect, not #1296's.
    lookup_only = {
        "dependentLookups": [{"name": "domainId", "method": "GET", "path": "/domains",
                              "parameters": [{"inQuery": "name", "inCustomResource": "spec.domain"}]}],
        "verbsDescription": [
            {"action": "get", "path": "/things/{id}",
             "fieldMapping": [{"inPath": "id", "inCustomResource": "status.id"}]},
            {"action": "create", "path": "/things",
             "fieldMapping": [{"inBody": "domain_id",
                               "resolver": {"type": "dependentLookup",
                                            "dependentLookup": {"name": "domainId"}}}]},
        ],
    }
    flagged = resolver_only_read_params(lookup_only)
    if flagged:
        fails.append("self-check: the sweep flagged %s on a kind whose only resolver is on CREATE "
                     "and whose lookup query is its own request -- that over-reports a different "
                     "defect as #1296" % (flagged,))

    print("self-check: 6 detector cases behave (incl. lookup queries out of scope)")

    rds = restdefs(render(CHART))
    checked = 0

    for kind, env, cr, item, want_domain_filter in (
            ("IdentityDomain", "domain", CR_DOMAIN, DOMAIN_ITEM, False),
            ("IdentityProject", "project", CR_PROJECT, WANTED, True)):
        res = rds.get(kind)
        if res is None:
            fails.append("%s: no RestDefinition rendered, so its adoption contract was not checked "
                         "(enable it in values.yaml) -- this is not a pass" % kind)
            continue
        verb = findby(res)
        if verb is None:
            fails.append("%s: declares NO findby verb, so an object that already exists is never "
                         "adopted and the create re-fires every reconcile" % kind)
            continue
        checked += 1
        where = "%s findby %s %s" % (kind, verb.get("method"), verb.get("path"))

        # 1. items path
        if not verb.get("itemsPath"):
            fails.append("%s: no itemsPath, so the list item cannot be located" % where)

        # 2+3. the response mappings adoption depends on
        dests = response_dests(verb)
        if "%s.name" % env not in dests:
            fails.append("%s: no response mapping to %s.name. normalizeItems is a NO-OP without one, "
                         "so the enveloped identifier is absent from a flat item, nothing matches, and "
                         "rdc acts on a no-match by CREATING a duplicate" % (where, env))
        if "%s.id" % env not in dests:
            fails.append("%s: no response mapping to status.%s.id, so an ADOPTED object has no id and "
                         "its get/update/delete -- which take {id} from there -- cannot run" % (where, env))

        # 4+5. domain scoping, asserted as a difference between the two kinds
        q = query_params(verb)
        if want_domain_filter and "domain_id" not in q:
            fails.append("%s: filters on %s but NOT domain_id. A project name is unique only within a "
                         "domain, so this adopts a same-named project in ANOTHER domain whenever "
                         "exactly one exists (two or more fail closed and wedge the CR instead)"
                         % (where, sorted(q)))
        if not want_domain_filter and "domain_id" in q:
            fails.append("%s: filters on domain_id, but Keystone domains have no owning domain" % where)

        # the declaration actually adopts the object it was given
        if not matches(normalize(item, verb), cr, res.get("identifiers") or [],
                       verb.get("identifiersMatchPolicy") or "OR"):
            fails.append("%s: the declared mappings and identifiers do NOT match the object they "
                         "describe, so nothing would ever be adopted" % where)

    # The decoy must be excluded by the project query, not by luck.
    pv = findby(rds.get("IdentityProject") or {})
    if pv and "domain_id" in query_params(pv):
        if DECOY["domain_id"] == CR_PROJECT["project"]["domain_id"]:
            fails.append("negative control is broken: the decoy shares the CR's domain")

    fails += grant_problems(rds.get("IdentityGroupRoleAssignment"))
    if not grant_problems(None):
        fails.append("self-check: a missing IdentityGroupRoleAssignment was not reported")

    # ---- chart-wide sweep: a READ parameter whose ONLY source is a resolver ---------------------
    # Before oasgen-provider 1.16.0 a read (get, findby) never ran its lookups (#1296): a query filter was
    # dropped and the search went out unscoped, or a path parameter stayed a placeholder and the kind could
    # never be observed. So such a parameter is right only if the chart's declared minimum has the fix.
    # Only `verbsDescription` is read, never `dependentLookups`: a lookup builds its own request.
    minimum = declared_minimum()
    swept = 0
    for kind, res in sorted(rds.items()):
        for action, loc, param, path in resolver_only_read_params(res):
            swept += 1
            if action == "get":
                fails.append("%s get %s: %s '%s' comes only from a lookup. The controller asks whether a get can "
                             "be addressed WITHOUT running lookups (IsResourceKnown, up to oasgen-provider 1.26.2 "
                             "at least), so this get is never called and the kind never becomes Ready. Use a findby"
                             % (kind, path, loc, param))
            if minimum < READS_RESOLVE_FROM:
                fails.append("%s %s %s: %s '%s' comes only from a lookup, which a read does not run before "
                             "oasgen-provider %d.%d.%d (#1296), but README.md declares >= %d.%d.%d"
                             % ((kind, action, path, loc, param) + READS_RESOLVE_FROM + minimum))
    if not swept:
        fails.append("the sweep found no read parameter that comes only from a lookup, though IdentityGroup, "
                     "IdentityGroupRoleAssignment and IdentityUser have them: it read nothing")

    if fails:
        print("FAILURES:")
        for f in fails:
            print("  -", f)
        sys.exit(1)
    print("checked the adoption contract of %d findby verb(s): the domain_id filter is DECLARED "
          "on the project findby" % checked)
    print("%d read parameter(s) come only from a lookup; the declared minimum oasgen-provider runs them" % swept)
    print("ALL FINDBY ADOPTION CONTRACT TESTS PASSED")


if __name__ == "__main__":
    main()
