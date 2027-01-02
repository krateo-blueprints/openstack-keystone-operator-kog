#!/usr/bin/env python3
"""The update of an IdentityFederationProvider never names a domain, and a changed domain_id is refused by the cluster.

Keystone takes the domain only when the identity provider is made. A PATCH that names it, even with the same value, gets 400
("Additional properties are not allowed"), so an object with domain_id could never be edited. Left out without the second half, a
changed domain_id would be sent nowhere and compared for ever. Renders the chart, runs the update's own jq program on a body, and
plants faults; each must be found. Needs helm and jq.
Exit 0: pass. 1: fail. 2: nothing checked.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import yaml

CHART = os.environ.get("CHART_DIR", "helm/openstack-keystone-operator-kog")
BODY = {"identity_provider": {"enabled": True, "description": "b", "domain": "one", "domain_id": "d1", "remote_ids": ["r"]}}
SENT = {"identity_provider": {"enabled": True, "description": "b", "remote_ids": ["r"]}}


def void(text):
    print("VOID: " + text)
    sys.exit(2)


def load():
    for tool in ("helm", "jq"):
        if not shutil.which(tool):
            void(tool + " is not installed")
    with tempfile.TemporaryDirectory() as tmp:
        dst = os.path.join(tmp, "c")
        shutil.copytree(CHART, dst)
        p = os.path.join(dst, "Chart.yaml")
        with open(p) as f:
            text = f.read().replace("CHART_VERSION", "0.0.0-test")
        with open(p, "w") as f:
            f.write(text)
        r = subprocess.run(["helm", "template", "r", dst, "--set", "authBridge.osInterface=public",
                            "-s", "templates/rd-identity-provider.yaml", "-s", "templates/configmap-identity-provider.yaml"],
                           capture_output=True, text=True)
        if r.returncode:
            void("helm template failed:\n" + r.stderr[:2000])
    docs = {d["kind"]: d for d in yaml.safe_load_all(r.stdout) if d}
    if set(docs) != {"RestDefinition", "ConfigMap"}:
        void("rendered %s, expected one RestDefinition and one ConfigMap" % sorted(docs))
    update = [v for v in docs["RestDefinition"]["spec"]["resource"]["verbsDescription"] if v["action"] == "update"]
    # The OpenAPI document is read as rendered: the file in assets/ is a helm template, not YAML.
    openapi, = docs["ConfigMap"]["data"].values()
    field = yaml.safe_load(openapi)["components"]["schemas"]["IdPSpec"]["properties"]["domain_id"]
    if len(update) != 1:
        void("the definition has %d update verbs" % len(update))
    return update[0].get("requestTransform", {}).get("inline", "."), [v.get("rule") for v in field.get("x-kubernetes-validations", [])]


def problems(program, rules):
    out = []
    r = subprocess.run(["jq", "-c", program], input=json.dumps(BODY), capture_output=True, text=True)
    got = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else r.stderr.strip()[:200]
    if got != SENT:
        out.append("the update sends %s, expected %s" % (got, SENT))
    if "self == oldSelf" not in rules:
        out.append("a changed domain_id is not refused by the cluster")
    return out


def main():
    program, rules = load()
    found = problems(program, rules)
    for f in found:
        print("FAIL: " + f)
    planted = (("domain_id is sent", ".identity_provider |= del(.domain)", rules), ("domain is sent", ".identity_provider |= del(.domain_id)", rules),
               ("nothing is taken out", ".", rules), ("no rule on domain_id", program, []))
    missed = [n for n, p, r in planted if not problems(p, r)]
    for n in missed:
        print("FAIL: self-check: not found: " + n)
    if found or missed:
        return 1
    print("ok: the update names no domain, a changed domain_id is refused; %d planted faults found" % len(planted))
    return 0


if __name__ == "__main__":
    sys.exit(main())
