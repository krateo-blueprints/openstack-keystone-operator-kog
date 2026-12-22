#!/usr/bin/env python3
"""CI gate: every key in a chart's values.yaml is declared in its values.schema.json.

WHY. core-provider turns values.schema.json into the CRD of the chart's Composition kind. A key the schema does not declare is
not in that CRD: a server-side apply that names it is refused ("field not declared in schema"), and any other apply drops it
without a word. Helm itself does not mind, so a chart can carry the gap for months. Up to 0.5.0 this chart declared 7 of its
11 kinds; the four missing ones were group_role_assignment and the three that single sign-on needs (2026-12-22).

A map whose schema has `additionalProperties` or `x-kubernetes-preserve-unknown-fields`, or no `properties` at all, is free-form.
usage: check-schema-declares-values.py [root]   exit 0 all declared, 1 a key is not, 2 nothing could be checked
"""
import json
import os
import sys

import yaml


def undeclared(schema, values, path=""):
    """[path] of every key in `values` that `schema` does not declare."""
    if isinstance(values, list):
        items = schema.get("items")
        return [p for i, v in enumerate(values) for p in undeclared(items, v, "%s[%d]." % (path.rstrip("."), i))] if isinstance(items, dict) else []
    props = schema.get("properties")
    if not isinstance(values, dict) or props is None or schema.get("additionalProperties") or schema.get("x-kubernetes-preserve-unknown-fields"):
        return []
    out = []
    for k, v in values.items():
        out += undeclared(props[k], v, path + k + ".") if k in props else [path + k]
    return out


def self_test():
    s = {"properties": {"a": {"properties": {"b": {"type": "boolean"}}}, "free": {"type": "object"}, "map": {"additionalProperties": {"type": "string"}, "properties": {}},
                        "l": {"type": "array", "items": {"properties": {"n": {}}}}}}
    cases = [({"a": {"b": True}}, []), ({"a": {"c": 1}}, ["a.c"]), ({"x": 1}, ["x"]), ({"free": {"any": 1}, "map": {"k": "v"}}, []),
             ({"l": [{"n": 1}, {"m": 2}]}, ["l[1].m"]), ({}, [])]
    wrong = [(v, want, undeclared(s, v)) for v, want in cases if undeclared(s, v) != want]
    for w in wrong:
        print("SELF-TEST WRONG:", w)
    return not wrong


def main():
    root, checked, bad = sys.argv[1] if len(sys.argv) > 1 else ".", 0, 0
    if not self_test():
        return 2
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in (".git", "node_modules", "charts")]
        if not {"Chart.yaml", "values.yaml", "values.schema.json"} <= set(files):
            continue
        checked += 1
        schema, values = json.load(open(os.path.join(d, "values.schema.json"))), yaml.safe_load(open(os.path.join(d, "values.yaml"))) or {}
        for p in undeclared(schema, values):
            bad += 1
            print("::error file=%s::%s is in values.yaml but not declared here: the Composition's CRD will refuse or drop it" % (os.path.join(d, "values.schema.json"), p))
    if not checked:
        print("FAILED MEASUREMENT: no chart with values.yaml and values.schema.json under", root)
        return 2
    print("%d chart(s) checked, %d undeclared key(s)" % (checked, bad))
    return 1 if bad else 0


sys.exit(main())
