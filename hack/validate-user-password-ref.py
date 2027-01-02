#!/usr/bin/env python3
"""IdentityUser reads its password from the Secret on create AND on update, beside what the two verbs need otherwise.

Without the entry on create a user is made without a password. Without it on update a changed Secret never reaches Keystone,
because the controller watches the Secrets of the update verb only. Neither shows an error: the object is Ready. The same lists
also carry the mark that lets the object find its own user again (create) and the user's id (update), so an edit of one
must not lose the other. Renders the chart, then plants faults in the result; each must be found. Needs helm.
Exit 0: pass. 1: fail. 2: nothing checked.
"""
import copy
import os
import shutil
import subprocess
import sys
import tempfile

import yaml

CHART = os.environ.get("CHART_DIR", "helm/openstack-keystone-operator-kog")
REF = "spec.user.password_ref"
PASSWORD = {
    "inBody": "user.password",
    "inCustomResource": REF,
    "resolver": {
        "type": "secretRef",
        "secretRef": {"nameFromCustomResource": REF + ".name", "keyFromCustomResource": REF + ".key"},
        "when": {"customResourceFieldPresent": REF + ".name"},
    },
}
MARK = {"inBody": "user.krateo_owner_uid", "inCustomResource": "metadata.uid"}
ID = {"inPath": "id", "inCustomResource": "status.user.id"}


def void(text):
    print("VOID: " + text)
    sys.exit(2)


def definition():
    if not shutil.which("helm"):
        void("helm is not installed")
    with tempfile.TemporaryDirectory() as tmp:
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


def problems(res):
    out = []
    verbs = {v["action"]: v for v in res["verbsDescription"]}
    for action, other, why in (("create", MARK, "the mark of this object"), ("update", ID, "the user's id")):
        verb = verbs.get(action) or {}
        kept = verb.get("fieldMapping") or []
        both = kept + (verb.get("requestFieldMapping") or [])
        if kept.count(PASSWORD) != 1:
            out.append("%s: the password from the Secret isn't in fieldMapping exactly once, as it must be" % action)
        if [m for m in both if m.get("inBody") == "user.password"] != [PASSWORD]:
            out.append("%s: something else writes user.password too, or nothing does" % action)
        if both.count(other) != 1:
            out.append("%s: %s is missing" % (action, why))
    return out


def main():
    res = definition()
    bad = problems(res)
    for b in bad:
        print("FAIL: " + b)
    if bad:
        return 1

    def drop(action, entry):
        def change(verbs):
            verbs[action]["fieldMapping"].remove(entry)
        return change

    def older_list(verbs):
        verbs["update"]["requestFieldMapping"] = verbs["update"].pop("fieldMapping")

    def no_guard(verbs):
        next(m for m in verbs["create"]["fieldMapping"] if m == PASSWORD)["resolver"].pop("when")

    faults = (("create without the password", drop("create", PASSWORD)), ("update without the password", drop("update", PASSWORD)),
              ("create without the mark", drop("create", MARK)), ("update without the id", drop("update", ID)),
              ("the list that has no resolver", older_list), ("no guard", no_guard))
    for text, change in faults:
        broken = copy.deepcopy(res)
        change({v["action"]: v for v in broken["verbsDescription"]})
        if not problems(broken):
            void("self-test: not found: " + text)
    print("self-test: %d planted faults are found" % len(faults))
    print("PASS: the password comes from the Secret on create and update, beside the mark and the id")
    return 0


if __name__ == "__main__":
    sys.exit(main())
