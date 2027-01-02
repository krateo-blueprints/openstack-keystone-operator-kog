#!/usr/bin/env python3
"""Refuse a RestDefinition field that the cluster would silently drop.

The API server removes ("prunes") every field a CRD's schema does not declare, without an error. Up to
0.6.0 IdentityApplicationCredential had its Secret resolver under `requestFieldMapping`, whose entries have
no `resolver` field: the entry arrived without it and the Secret was never read. The manifest looked right,
every other gate read the manifest, so nothing was red. This gate reads what the CRD keeps.

Every RestDefinition of the chart is rendered, with ALL kinds switched on, and every field is looked up
in the field list of the oldest oasgen-provider this chart supports (the minimum in README.md).
hack/restdefinition-fields-<version>.json is that list, taken from the CRD of that tag. After raising the
minimum, make the new one:

    python3 hack/check-restdefinition-fields.py --write <version> <ogen.krateo.io_restdefinitions.yaml>

Usage: check-restdefinition-fields.py [chart-dir]
       check-restdefinition-fields.py --files <list.json> <file or directory>...
         reads template files as text, without helm: for a repository that is not laid out like this one
Exit 0: every field is kept. 1: a field would be dropped. 2: nothing could be checked, which is not a pass.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CHART = os.path.join(os.path.dirname(HERE), "helm", "openstack-keystone-operator-kog")


def void(text):
    print("VOID: " + text)
    sys.exit(2)


def trim(schema):
    """Only what decides pruning: properties, items, and whether unknown fields are kept."""
    if schema.get("x-kubernetes-preserve-unknown-fields"):
        return "any"
    if isinstance(schema.get("additionalProperties"), dict):
        return {"values": trim(schema["additionalProperties"])}
    if schema.get("additionalProperties") is True:
        return "any"
    if "items" in schema:
        return {"items": trim(schema["items"])}
    if "properties" in schema:
        return {"fields": {k: trim(v) for k, v in schema["properties"].items()}}
    return "value"


def dropped(value, known, path):
    """Paths of `value` the API server would remove."""
    if known == "any":
        return []
    if isinstance(value, list):
        inner = known.get("items") if isinstance(known, dict) else None
        if inner is None:
            return [path + " (a list, which the CRD does not declare here)"]
        return [d for i, v in enumerate(value) for d in dropped(v, inner, "%s[%d]" % (path, i))]
    if isinstance(value, dict):
        if isinstance(known, dict) and "values" in known:
            return [d for k, v in value.items() for d in dropped(v, known["values"], path + "." + k)]
        fields = known.get("fields", {}) if isinstance(known, dict) else {}
        out = []
        for k, v in value.items():
            if k in fields:
                out += dropped(v, fields[k], path + "." + k)
            else:
                out.append(path + "." + k)
        return out
    return []


def check(docs, known):
    """-> (number of RestDefinitions, [messages])"""
    n, bad = 0, []
    for d in docs:
        if not isinstance(d, dict) or d.get("kind") != "RestDefinition":
            continue
        n += 1
        name = (d.get("metadata") or {}).get("name", "?")
        for p in dropped(d.get("spec"), known["fields"]["spec"], "spec"):
            m = re.match(r"spec\.resource\.verbsDescription\[(\d+)\]", p)
            if m:
                p += "  (verb %s)" % d["spec"]["resource"]["verbsDescription"][int(m.group(1))].get("action")
            bad.append("%s: %s" % (name, p))
    return n, bad


def self_test(known):
    def rd(entry_list, entry, extra=None):
        verb = {"action": "create", "method": "POST", "path": "/things", entry_list: [entry]}
        verb.update(extra or {})
        return {"kind": "RestDefinition", "metadata": {"name": "t"},
                "spec": {"oasPath": "configmap://a/b/c", "resourceGroup": "g",
                         "resource": {"kind": "Thing", "verbsDescription": [verb]}}}
    resolver = {"inBody": "secret", "inCustomResource": "spec.ref",
                "resolver": {"type": "secretRef", "secretRef": {"nameFromCustomResource": "spec.ref.name",
                                                                "keyFromCustomResource": "spec.ref.key"}}}
    cases = [
        ("a resolver under fieldMapping is kept", rd("fieldMapping", resolver), []),
        ("a resolver under requestFieldMapping is dropped", rd("requestFieldMapping", resolver),
         ["spec.resource.verbsDescription[0].requestFieldMapping[0].resolver"]),
        ("a misspelled verb field is dropped", rd("fieldMapping", resolver, {"succesCodes": [202]}),
         ["spec.resource.verbsDescription[0].succesCodes"]),
    ]
    for text, doc, want in cases:
        n, bad = check([doc], known)
        got = [b.split(": ", 1)[1].split("  ")[0] for b in bad]
        if n != 1 or got != want:
            void("self-test failed: %s: got %s" % (text, got))
    print("self-test: %d cases behave" % len(cases))


def render(chart):
    """A copy of the chart, CHART_VERSION stamped (helm refuses it as a version), every kind switched on."""
    if not shutil.which("helm"):
        void("helm is not installed")
    with open(os.path.join(chart, "values.yaml")) as f:
        kinds = sorted((yaml.safe_load(f) or {}).get("restdefinitions") or {})
    if not kinds:
        void("%s/values.yaml lists no restdefinitions" % chart)
    tmp = tempfile.mkdtemp()
    try:
        dst = os.path.join(tmp, "chart")
        shutil.copytree(chart, dst)
        cy = os.path.join(dst, "Chart.yaml")
        with open(cy) as f:
            text = f.read().replace("CHART_VERSION", "0.0.0-ci")
        with open(cy, "w") as f:
            f.write(text)
        cmd = ["helm", "template", "release", dst]
        for values in sorted(glob.glob(os.path.join(dst, "ci", "*-values.yaml"))):
            cmd += ["-f", values]
        for k in kinds:
            cmd += ["--set", "restdefinitions.%s.enabled=true" % k]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            void("helm template failed:\n" + r.stderr[:2000])
        return kinds, [d for d in yaml.safe_load_all(r.stdout) if d]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read_files(paths):
    """Template files as text: a line that is only a template expression is dropped, others get a word."""
    docs, unread = [], []
    files = [p for p in paths if os.path.isfile(p)]
    for p in paths:
        for d, _, names in os.walk(p):
            files += [os.path.join(d, n) for n in names if n.endswith((".yaml", ".yml"))]
    for p in sorted(files):
        with open(p, errors="replace") as f:
            text = f.read()
        if not re.search(r"^kind:\s*RestDefinition\s*$", text, re.M):
            continue
        text = re.sub(r"\{\{-?\s*/\*.*?\*/\s*-?\}\}", "", text, flags=re.S)
        lines = [re.sub(r"\{\{.*?\}\}", "TPL", ln) for ln in text.splitlines()
                 if not ln.strip() or re.sub(r"\{\{.*?\}\}", "", ln).strip()]
        try:
            for d in yaml.safe_load_all("\n".join(lines)):
                if isinstance(d, dict) and d.get("kind") == "RestDefinition":
                    d.setdefault("metadata", {})["name"] = p
                    docs.append(d)
        except yaml.YAMLError as e:
            unread.append("%s: %s" % (p, str(e).splitlines()[0]))
    return docs, unread


def main(argv):
    if argv[:1] == ["--write"]:
        version, crd = argv[1:]
        with open(crd) as f:
            versions = yaml.safe_load(f)["spec"]["versions"]
        if len(versions) != 1:
            void("the CRD has %d versions; this gate knows one" % len(versions))
        out = os.path.join(HERE, "restdefinition-fields-%s.json" % version)
        with open(out, "w") as f:
            json.dump(trim(versions[0]["schema"]["openAPIV3Schema"]), f, indent=1, sort_keys=True)
            f.write("\n")
        print("wrote " + out)
        return 0

    if argv[:1] == ["--files"]:
        with open(argv[1]) as f:
            known = json.load(f)
        self_test(known)
        docs, unread = read_files(argv[2:])
        for u in unread:
            print("UNREAD: " + u)
        n, bad = check(docs, known)
        want = n
        source = argv[1]
        if unread:
            bad = bad or ["(files above could not be read)"]
    else:
        chart = argv[0] if argv else DEFAULT_CHART
        with open(os.path.join(os.path.dirname(HERE), "README.md")) as f:
            m = re.search(r"oasgen-provider\s*>=\s*(\d+\.\d+\.\d+)", f.read())
        if not m:
            void("README.md states no minimum oasgen-provider")
        source = os.path.join(HERE, "restdefinition-fields-%s.json" % m.group(1))
        if not os.path.isfile(source):
            void("no field list for the minimum oasgen-provider %s: make it with --write" % m.group(1))
        with open(source) as f:
            known = json.load(f)
        self_test(known)
        kinds, docs = render(chart)
        n, bad = check(docs, known)
        want = len(kinds)
    if n == 0:
        void("no RestDefinition found")
    if n != want:
        void("values.yaml lists %d kinds but %d RestDefinitions were rendered" % (want, n))
    for b in bad:
        print("DROPPED  " + b)
    print("%s: %d RestDefinitions, %d field(s) the cluster would drop (by %s)"
          % ("FAIL" if bad else "PASS", n, len(bad), os.path.basename(source)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
