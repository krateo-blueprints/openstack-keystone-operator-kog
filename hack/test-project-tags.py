#!/usr/bin/env python3
"""Gate: IdentityProject carries Keystone's native project tags end to end.

Renders the chart with helm (CHART_VERSION stamped into a temp copy) and checks, from the rendered
RestDefinition and its OAS ConfigMap:

  1. the create body (POST /projects) and the update body (PATCH /projects/{id}) have
     project.tags, an array of strings: oasgen builds the CRD's spec.project.tags from this;
  2. the get response (GET /projects/{id}) has project.tags, so drift on tags is observable;
  3. the verbs' jq transforms (run with the real `jq`) sort tags on the way out and in, leave a project
     without tags untouched and still drop `domain` on create/update;
  4. a model of rest-dynamic-controller's drift rule (ordered, only the CR's elements compared, see
     internal/tools/comparison/comparison.go) reports drift when the remote tags differ from the spec
     and none when they match, so the update verb is reached with the spec's tags.

SELF-TEST (negative control). The same checks run on a mutant of the render with every `tags` property
removed (the chart before this change): every schema check must FAIL on it, otherwise the gate proves
nothing. Exit 0 = all green. Needs helm, jq and pyyaml.
"""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "helm" / "openstack-keystone-operator-kog"


def render():
    with tempfile.TemporaryDirectory() as t:
        dst = Path(t) / "chart"
        shutil.copytree(CHART, dst)
        cf = dst / "Chart.yaml"
        cf.write_text(cf.read_text().replace("CHART_VERSION", "0.0.0-ci"))
        out = subprocess.run(["helm", "template", "r", str(dst)], check=True, capture_output=True, text=True).stdout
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
    return bool(p) and p.get("type") == "array" and p.get("items", {}).get("type") == "string"


def schema_checks(oas):
    return {
        "create body has project.tags (array of string)": is_string_array(tags_prop(oas, body_schema(oas, "/projects", "post"))),
        "update body has project.tags (array of string)": is_string_array(tags_prop(oas, body_schema(oas, "/projects/{id}", "patch"))),
        "get response has project.tags (array of string)": is_string_array(tags_prop(oas, resp_schema(oas, "/projects/{id}", "get", "200"))),
    }


def jq(expr, doc):
    r = subprocess.run(["jq", "-c", expr], input=json.dumps(doc), capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def compare_existing(cr, remote):
    """Model of comparison.CompareExisting: keys absent on either side ignored, slices ordered and
    prefix-compared (the CR's elements only), scalars by value."""
    for k, v in cr.items():
        if k not in remote:
            continue
        rv = remote[k]
        if isinstance(v, dict):
            if not compare_existing(v, rv):
                return False
        elif isinstance(v, list):
            if len(v) > len(rv) or any(a != b for a, b in zip(v, rv)):
                return False
        elif v != rv:
            return False
    return True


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
        check(f"{action}: tags sorted, domain dropped", out == {"project": {"name": "p", "tags": ["a=1", "b=2"]}})
        out = jq(expr, {"project": {"name": "p", "domain": "d"}})
        check(f"{action}: no tags -> no tags key added", out == {"project": {"name": "p"}})
    gexpr = verbs["get"].get("responseTransform", {}).get("inline", ".")
    check("get verb declares a responseTransform", "responseTransform" in verbs["get"])
    check("get: remote tags sorted", jq(gexpr, {"project": {"id": "1", "tags": ["z", "a=1"]}}) == {"project": {"id": "1", "tags": ["a=1", "z"]}})
    check("get: response without tags untouched", jq(gexpr, {"project": {"id": "1"}}) == {"project": {"id": "1"}})

    print("drift (model of the controller's comparison)")
    spec = {"project": {"name": "p", "tags": ["a=1", "b=2"]}}
    remote = lambda tags: jq(gexpr, {"project": {"name": "p", "id": "1", "tags": tags}})
    check("remote tags equal the spec (any remote order) -> no update", compare_existing(spec, remote(["b=2", "a=1"])))
    check("remote tag value changed -> drift -> update", not compare_existing(spec, remote(["a=1", "b=3"])))
    check("remote tag removed -> drift -> update", not compare_existing(spec, remote(["a=1"])))
    update_body = jq(verbs["update"]["requestTransform"]["inline"], spec)
    check("the update body carries the spec's tags", update_body.get("project", {}).get("tags") == ["a=1", "b=2"])

    print("self-test (negative control: the chart before this change)")
    mutant = copy.deepcopy(oas)
    for s in mutant["components"]["schemas"].values():
        s.get("properties", {}).pop("tags", None)
    res = schema_checks(mutant)
    for d, ok in res.items():
        check(f"mutant without tags FAILS: {d}", not ok)

    if fails:
        print(f"\n{len(fails)} failure(s)")
        sys.exit(1)
    print("\nall green")


if __name__ == "__main__":
    main()
