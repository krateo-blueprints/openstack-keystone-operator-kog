#!/usr/bin/env python3
"""Gate: IdentityProject carries Keystone's native project tags end to end.

Renders the chart with helm (CHART_VERSION stamped into a temp copy) and checks, from the rendered
RestDefinition and its OAS ConfigMap:

  1. the create body (POST /projects) and the update body (PATCH /projects/{id}) have
     project.tags, an array of strings: oasgen builds the CRD's spec.project.tags from this;
  2. the get response (GET /projects/{id}) has project.tags, so drift on tags is observable;
  3. the tags property is declared `uniqueItems: true` with string items on all three: that is what makes
     rest-dynamic-controller (>= 0.62.0, #617) compare it as a SET, order-insensitively and exactly, so no
     sort transform is needed, and the verbs carry none (create/update only drop `domain`);
  4. a model of that set rule reports drift when a remote tag is added, removed or changed and none when the
     remote holds the same tags in any order, so the update is reached with the spec's tags. (Measured on
     rest-dynamic-controller 1.0.0 with the real comparer: see docs/log.md.)

  5. the Keystone limits are in the REQUEST schema, so the generated CRD refuses a bad tag at admission
     instead of Keystone answering 400 inside a reconcile loop (keystone/resource/schema.py,
     stable/2026.1: at most 80 unique tags, each 1-255 characters matching ^[^,/]*$). The rendered CRD
     comes from oasgen-provider's own generator (oasgen-render), at $OASGEN_RENDER_URL: REQUIRED, the gate
     fails without it (a gate with no input must fail). A CR with a `/` tag, a `,` tag, an empty tag, a
     256-character tag or 81 tags is refused by the schema, and a duplicate by the list-type set marker; 80 tags and a 255-character tag are accepted.
     The response schema stays permissive.

SELF-TEST (negative control). The same checks run on a mutant of the render with every `tags` property
removed (the chart before this change), and one with `uniqueItems` removed: every schema check must FAIL on them, otherwise the gate proves
nothing. Exit 0 = all green. Needs helm, jq and pyyaml.
"""
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import urllib.request

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "helm" / "openstack-keystone-operator-kog"


def render():
    with tempfile.TemporaryDirectory() as t:
        dst = Path(t) / "chart"
        shutil.copytree(CHART, dst)
        cf = dst / "Chart.yaml"
        cf.write_text(cf.read_text().replace("CHART_VERSION", "0.0.0-ci"))
        out = subprocess.run(["helm", "template", "r", str(dst), "--set", "authBridge.osInterface=internal"], check=True, capture_output=True, text=True).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    rd = next(d for d in docs if d["kind"] == "RestDefinition" and d["metadata"]["name"].endswith("-project"))
    cm = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-project"))
    return rd, yaml.safe_load(cm["data"]["project.yaml"])


def resolve(oas, node):
    while "$ref" in node:
        node = oas["components"]["schemas"][node["$ref"].rsplit("/", 1)[1]]
    return node


def body_schema(oas, path, method):
    op = oas["paths"][path][method]
    return resolve(oas, op["requestBody"]["content"]["application/json"]["schema"])


def resp_schema(oas, path, method, code):
    return resolve(oas, oas["paths"][path][method]["responses"][code]["content"]["application/json"]["schema"])


def tags_prop(oas, schema):
    project = resolve(oas, schema["properties"]["project"])
    return project["properties"].get("tags")


def is_string_array(p):
    return bool(p) and p.get("type") == "array" and p.get("items", {}).get("type") == "string" and p.get("uniqueItems") is True


def schema_checks(oas):
    return {
        "create body has project.tags (unique array of string)": is_string_array(tags_prop(oas, body_schema(oas, "/projects", "post"))),
        "update body has project.tags (unique array of string)": is_string_array(tags_prop(oas, body_schema(oas, "/projects/{id}", "patch"))),
        "get response has project.tags (unique array of string)": is_string_array(tags_prop(oas, resp_schema(oas, "/projects/{id}", "get", "200"))),
    }


def jq(expr, doc):
    r = subprocess.run(["jq", "-c", expr], input=json.dumps(doc), capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def compare_existing(cr, remote):
    """Model of Comparer.CompareExisting on rest-dynamic-controller 1.0.0: keys absent on either side
    ignored, a set-typed array an exact multiset, scalars by value."""
    for k, v in cr.items():
        if k not in remote:
            continue
        rv = remote[k]
        if isinstance(v, dict):
            if not compare_existing(v, rv):
                return False
        elif isinstance(v, list):
            if sorted(v) != sorted(rv):  # uniqueItems + scalar items: an exact multiset (comparison.go compareAsMultiset)
                return False
        elif v != rv:
            return False
    return True


def crd_tags_schema(rd, oas):
    url = os.environ.get("OASGEN_RENDER_URL")
    if not url:
        return None
    req = json.dumps({"restDefinitions": [rd], "oas": {rd["spec"]["oasPath"]: yaml.safe_dump(oas)}}).encode()
    request = urllib.request.Request(url, data=req, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as r:
        res = json.load(r)
    crd = next(c for c in res["crds"] if c["spec"]["names"]["kind"] == rd["spec"]["resource"]["kind"])
    root = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
    return root["properties"]["spec"]["properties"]["project"]["properties"]["tags"]


def main():
    rd, oas = render()
    fails = []

    def check(desc, ok):
        print(("  ok   " if ok else "  FAIL ") + desc)
        if not ok:
            fails.append(desc)

    print("schema")
    for d, ok in schema_checks(oas).items():
        check(d, ok)

    verbs = {v["action"]: v for v in rd["spec"]["resource"]["verbsDescription"]}
    print("transforms")
    for action in ("create", "update"):
        expr = verbs[action].get("requestTransform", {}).get("inline", ".")
        out = jq(expr, {"project": {"name": "p", "domain": "d", "tags": ["b=2", "a=1"]}})
        check(f"{action}: domain dropped, tags sent as given", out == {"project": {"name": "p", "tags": ["b=2", "a=1"]}})
    check("get declares no responseTransform (set semantics need none)", "responseTransform" not in verbs["get"])

    print("drift (model of the controller's set comparison)")
    spec = {"project": {"name": "p", "tags": ["a=1", "b=2"]}}
    remote = lambda tags: {"project": {"name": "p", "id": "1", "tags": tags}}
    check("remote holds the same tags in another order -> no update", compare_existing(spec, remote(["b=2", "a=1"])))
    check("remote tag value changed -> drift -> update", not compare_existing(spec, remote(["a=1", "b=3"])))
    check("remote tag removed -> drift -> update", not compare_existing(spec, remote(["a=1"])))
    check("remote tag added -> drift -> update", not compare_existing(spec, remote(["a=1", "b=2", "c=3"])))
    update_body = jq(verbs["update"]["requestTransform"]["inline"], spec)
    check("the update body carries the spec's tags", sorted(update_body.get("project", {}).get("tags", [])) == ["a=1", "b=2"])

    print("admission (the generated CRD's tags schema)")
    tags = crd_tags_schema(rd, oas)
    if tags is None:
        check("OASGEN_RENDER_URL is set (the CRD-level checks need oasgen-render)", False)
    else:
        accepted = lambda value: jsonschema.Draft7Validator(tags).is_valid(value)
        check("a normal key=value list is accepted", accepted(["a=1", "env=prod"]))
        check("80 tags are accepted", accepted([f"t{i}" for i in range(80)]))
        check("a 255-character tag is accepted", accepted(["x" * 255]))
        check("81 tags are refused", not accepted([f"t{i}" for i in range(81)]))
        check("a tag with / is refused", not accepted(["a/b"]))
        check("a tag with , is refused", not accepted(["a,b"]))
        check("an empty tag is refused", not accepted([""]))
        check("a 256-character tag is refused", not accepted(["x" * 256]))
        # A CRD cannot carry uniqueItems: oasgen turns it into x-kubernetes-list-type: set, which the
        # apiserver enforces (a duplicate is refused) and which a JSON-schema validator does not know.
        check("duplicates are refused by the apiserver (x-kubernetes-list-type: set)", tags.get("x-kubernetes-list-type") == "set")
        # the response schema is not a gate on what Keystone stores
        resp_tags = tags_prop(oas, resp_schema(oas, "/projects/{id}", "get", "200"))
        check("the get response schema stays permissive (no maxItems, pattern or length)",
              not ({"maxItems"} & set(resp_tags)) and not ({"pattern", "minLength", "maxLength"} & set(resp_tags["items"])))
        loose = copy.deepcopy(oas)
        t = loose["components"]["schemas"]["ProjectSpec"]["properties"]["tags"]
        t.pop("maxItems"); t["items"] = {"type": "string"}
        ltags = crd_tags_schema(rd, loose)
        check("mutant without the limits FAILS: 81 tags refused", not (not jsonschema.Draft7Validator(ltags).is_valid([f"t{i}" for i in range(81)])))
        check("mutant without the limits FAILS: a / tag refused", not (not jsonschema.Draft7Validator(ltags).is_valid(["a/b"])))

    print("self-test (negative control: the chart before this change)")
    mutant = copy.deepcopy(oas)
    for s in mutant["components"]["schemas"].values():
        s.get("properties", {}).pop("tags", None)
    for d, ok in schema_checks(mutant).items():
        check(f"mutant without tags FAILS: {d}", not ok)
    nounique = copy.deepcopy(oas)
    for s in nounique["components"]["schemas"].values():
        (s.get("properties", {}).get("tags") or {}).pop("uniqueItems", None)
    for d, ok in schema_checks(nounique).items():
        check(f"mutant without uniqueItems FAILS: {d}", not ok)

    if fails:
        print(f"\n{len(fails)} failure(s)")
        sys.exit(1)
    print("\nall green")


if __name__ == "__main__":
    main()
