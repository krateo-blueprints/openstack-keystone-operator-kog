#!/usr/bin/env python3
"""IdentityUser finds again only the user it created, never a user that merely has the same name.

A user name is unique within a Keystone domain, so "same name, same domain" may be somebody else's user.
Adopting it would overwrite its password and delete it with the object. templates/rd-user.yaml therefore
writes the object's UID into the user it creates and looks for name AND UID. This test renders the chart,
runs the lookups' own jq programs on Keystone-shaped answers, and checks that the create and the lookups use
the same marker. The same checks must then refuse four broken copies of the definition.
What the controller does with it is proven on a cluster with a real Keystone, not here.
Needs helm and jq. Exit 0: pass. 1: fail. 2: nothing checked.
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile

import yaml

CHART = os.environ.get("CHART_DIR", "helm/openstack-keystone-operator-kog")
MARK = "krateo_owner_uid"
NOBODY = "no-user-of-this-object"
ME, OTHER = "0b5e-me", "77aa-other"


def void(text):
    print("VOID: " + text)
    sys.exit(2)


def definition():
    tmp = tempfile.mkdtemp()
    try:
        dst = os.path.join(tmp, "c")
        shutil.copytree(CHART, dst)
        p = os.path.join(dst, "Chart.yaml")
        with open(p) as f:
            text = f.read().replace("CHART_VERSION", "0.0.0-test")
        with open(p, "w") as f:
            f.write(text)
        r = subprocess.run(["helm", "template", "r", dst, "--set", "authBridge.osInterface=public",
                            "-s", "templates/rd-user.yaml"], capture_output=True, text=True)
        if r.returncode:
            void("helm template failed:\n" + r.stderr[:2000])
        return yaml.safe_load(r.stdout)["spec"]["resource"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def jq(program, body):
    r = subprocess.run(["jq", "-c", program], input=json.dumps(body), capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else "ERROR"


def answer(*owners, link=True):
    users = []
    for i, o in enumerate(owners):
        u = {"id": "id%d" % i, "name": "anna", "domain_id": "d1"}
        if o:
            u[MARK] = o
        users.append(u)
    q = "?domain_id=d1&%s=%s&name=anna" % (MARK, ME) if link else ""
    return {"users": users, "links": {"next": None, "previous": None, "self": "http://k/v3/users" + q}}


CASES = [
    ("no user", answer(), NOBODY),
    ("a foreign user without a marker", answer(None), NOBODY),
    ("a foreign user of another object", answer(OTHER), NOBODY),
    ("my user", answer(ME), "id0"),
    ("my user beside a foreign one", answer(None, ME), "id1"),
    ("two users with my UID", answer(ME, ME), "ERROR"),
    ("an answer without the query in its link", answer(None, link=False), "ERROR"),
]


def problems(res):
    out = []
    verbs = {v["action"]: v for v in res["verbsDescription"]}
    lookups = {lk["name"]: lk for lk in res.get("dependentLookups") or []}
    marks = [m for m in verbs["create"].get("fieldMapping") or [] if m.get("inBody") == "user." + MARK]
    if [m.get("inCustomResource") for m in marks] != ["metadata.uid"]:
        out.append("the create does not write metadata.uid to user.%s" % MARK)
    find = verbs.get("findby") or {}
    if find.get("path") != "/users/{id}":
        out.append("the findby does not address one user by id")
    used = {}
    for m in find.get("fieldMapping") or []:
        rs = m.get("resolver") or {}
        name = (rs.get("dependentLookup") or {}).get("name")
        if m.get("inPath") != "id" or name not in lookups:
            out.append("the findby takes a value from elsewhere than an owner lookup: %s" % m)
            continue
        used[name] = ((rs.get("when") or {}).get("customResourceFieldPresent"),
                      (rs["dependentLookup"].get("when") or {}).get("customResourceFieldAbsent"))
    dom = "spec.user.domain_id"
    if sorted(used.values(), key=str) != sorted([(dom, None), (None, dom)], key=str):
        out.append("the two lookups do not split on %s: %s" % (dom, used))
    for name, (present, _) in used.items():
        params = {p.get("inQuery"): p.get("inCustomResource") for p in lookups[name]["parameters"]}
        want = {"name": "spec.user.name", MARK: "metadata.uid"}
        if present:
            want["domain_id"] = dom
        if params != want:
            out.append("%s asks with %s, not %s" % (name, params, want))
        for text, body, expect in CASES:
            got = jq(lookups[name].get("select", "null"), body)
            if got != expect:
                out.append("%s, %s: got %s, not %s" % (name, text, got, expect))
    return out


def main():
    for tool in ("helm", "jq"):
        if not shutil.which(tool):
            void(tool + " is not installed")
    res = definition()
    bad = problems(res)
    for b in bad:
        print("FAIL: " + b)
    if bad:
        return 1

    def broken(change):
        c = copy.deepcopy(res)
        change(c)
        return c

    def verb(c, action):
        return next(v for v in c["verbsDescription"] if v["action"] == action)

    def by_name(c):
        for lk in c["dependentLookups"]:
            lk["select"] = ".users[0].id // \"%s\"" % NOBODY

    def other_marker(c):
        verb(c, "create")["fieldMapping"][0]["inBody"] = "user.owner"

    def no_domain(c):
        for lk in c["dependentLookups"]:
            lk["parameters"] = [p for p in lk["parameters"] if p.get("inQuery") != "domain_id"]

    def by_list(c):
        verb(c, "findby")["path"] = "/users"

    for text, change in (("adopts by name only", by_name), ("the create writes another field", other_marker),
                         ("the domain filter is missing", no_domain), ("the findby reads the list", by_list)):
        if not problems(broken(change)):
            void("self-test: a definition where %s was not refused" % text)
    print("self-test: 4 broken definitions are refused")
    print("PASS: %d answers, both lookups: only the user this object created is found" % len(CASES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
