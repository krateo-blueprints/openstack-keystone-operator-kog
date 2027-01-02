#!/usr/bin/env python3
"""The chart's caller token: required by default, off only on an explicit `false`, its Secret made without a value in the render.

Renders the chart and checks the bridge's Deployment, the Job that makes the Secret and its Role. Then faults are planted in
copies of the chart, and each must be found. Needs helm and PyYAML.
Usage: validate-caller-token.py <chart dir>
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

import yaml

BASE = ["--namespace", "ns", "--set", "authBridge.osInterface=public"]


def render(chart, *args):
    """-> (text, [documents]); raises with helm's message when the chart refuses."""
    r = subprocess.run(["helm", "template", "rel", chart, *BASE, *args], capture_output=True, text=True)
    if r.returncode:
        raise ValueError(r.stderr.strip()[-400:])
    return r.stdout, [d for d in yaml.safe_load_all(r.stdout) if d]


def kinds(docs, kind):
    return [d for d in docs if d["kind"] == kind]


def bridge(docs):
    pod = kinds(docs, "Deployment")[0]["spec"]["template"]["spec"]
    env = {e["name"]: e.get("value") for e in pod["containers"][0]["env"]}
    secrets = [v["secret"] for v in pod["volumes"] if v["name"] == "caller-token"]
    mounts = [m["mountPath"] for m in pod["containers"][0]["volumeMounts"] if m["name"] == "caller-token"]
    return env, secrets, mounts


def problems(chart):
    out = []

    def want(ok, text):
        if not ok:
            out.append(text)
    text, docs = render(chart)
    env, secrets, mounts = bridge(docs)
    want(env.get("CALLER_TOKEN_REQUIRED") == "true", "default: the bridge isn't told to require the token")
    want(mounts == [env.get("CALLER_TOKEN_DIR")], "default: the token's directory isn't mounted")
    want(len(secrets) == 1 and secrets[0].get("optional") is True, "default: the Secret isn't mounted as optional")
    name = secrets[0]["secretName"] if secrets else None
    jobs = kinds(docs, "Job")
    want(len(jobs) == 1, "default: no Job makes the Secret")
    if jobs:
        job_env = {e["name"]: e["value"] for e in jobs[0]["spec"]["template"]["spec"]["containers"][0]["env"]}
        want(job_env["SECRET_NAME"] == name and job_env["NAMESPACE"] == "ns", "the Job makes another Secret than the bridge reads")
        want(isinstance(json.loads(job_env["SECRET_LABELS"]), dict), "the Secret's labels aren't JSON")
        want(len(jobs[0]["metadata"]["name"]) <= 63, "the Job's name is too long")
    roles = kinds(docs, "Role") + kinds(docs, "ClusterRole")
    want([r["rules"] for r in roles] == [[{"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]}]], "the rights aren't exactly: create Secrets")
    accounts = [a for a in kinds(docs, "ServiceAccount") if jobs and a["metadata"]["name"] == jobs[0]["spec"]["template"]["spec"]["serviceAccountName"]]
    want([a.get("automountServiceAccountToken") for a in accounts] == [False], "the Job's account is mounted in every pod that uses it")
    want(jobs and jobs[0]["spec"]["template"]["spec"].get("automountServiceAccountToken") is True, "the Job's pod has no account token")
    want(not kinds(docs, "Secret"), "the render holds a Secret")
    want(render(chart)[0] == text, "two renders differ")
    want(kinds(render(chart, "--set", "authBridge.callerToken.secretName=other")[1], "Job")[0]["metadata"]["name"] != jobs[0]["metadata"]["name"] if jobs else True,
         "another Secret name keeps the Job's name, and a Job can't be changed")
    for args in (["--set", "authBridge.callerToken.required=null"], ["--set", "authBridge.callerToken=null"]):
        try:
            want(bridge(render(chart, *args)[1])[0].get("CALLER_TOKEN_REQUIRED") == "true", f"{args[1]} switches it off")
        except ValueError:
            pass    # a refused render opens nothing
    env, secrets, mounts = bridge(render(chart, "--set", "authBridge.callerToken.secretName=mine")[1])
    want(secrets and secrets[0]["secretName"] == "mine", "secretName isn't used")
    docs = render(chart, "--set", "authBridge.cloudsSecret=creds")[1]
    want([s["secretName"] for s in bridge(docs)[1]] == ["creds-caller-token"], "the default name doesn't follow the credentials Secret")
    with open(os.path.join(chart, "values.yaml"), encoding="utf-8") as f:
        openrc = "openrcSecret" in yaml.safe_load(f)["authBridge"]
    if openrc:
        docs = render(chart, "--set", "authBridge.cloudsSecret=creds", "--set", "authBridge.openrcSecret=rc")[1]
        want([s["secretName"] for s in bridge(docs)[1]] == ["rc-caller-token"], "the default name doesn't follow openrcSecret")
    def default_name(creds):
        return ([s["secretName"] for s in bridge(render(chart, "--set", "authBridge.cloudsSecret=" + creds)[1])[1]] or [""])[0]
    long = [default_name("c" * 249 + end) for end in ("aaaa", "bbbb")]
    want(all(len(n) <= 253 and n.endswith("-caller-token") for n in long), "a long credentials name gives a name that is too long")
    want(long[0] != long[1], "two long credentials names give one Secret")
    # other charts make this Secret in advance, so the cut is fixed: 231 characters, "-", 8 of the SHA-256 of the whole name
    for creds in ("abcdefghij" * 25, "c" * 230 + "-" + "d" * 19):
        cut = creds[:231].strip("-.") + "-" + hashlib.sha256(creds.encode()).hexdigest()[:8]
        want(default_name(creds) == cut + "-caller-token", "a name of 250 characters isn't cut the agreed way")
    docs = render(chart, "--set", "authBridge.callerToken.create=false")[1]
    want(bridge(docs)[0].get("CALLER_TOKEN_REQUIRED") == "true", "create false switches the check off")
    want(not any(kinds(docs, k) for k in ("Job", "Role", "RoleBinding")), "create false still makes the Secret")
    docs = render(chart, "--set", "authBridge.callerToken.required=false")[1]
    env, secrets, mounts = bridge(docs)
    want(env.get("CALLER_TOKEN_REQUIRED") == "false" and not secrets and not mounts, "required false doesn't switch it off")
    want(not any(kinds(docs, k) for k in ("Job", "Role", "RoleBinding")), "required false still makes the Secret")
    docs = render(chart, "--set", "fullnameOverride=" + "a" * 63)[1]
    want(all(len(d["metadata"]["name"]) <= 63 for d in docs) and all(len(s["secretName"]) <= 63 for s in bridge(docs)[1]), "a long name isn't cut")
    return out


FAULTS = [
    ("the check is off by default", "values.yaml", "    required: true\n", "    required: false\n"),
    ("the bridge isn't told", "templates/auth-bridge-deployment.yaml", "CALLER_TOKEN_REQUIRED", "CALLER_TOKEN_REQUIRE"),
    ("the Secret isn't optional", "templates/auth-bridge-deployment.yaml", "            optional: true\n", ""),
    ("an unset value switches it off", "templates/_helpers.tpl", '{{- if ne (toString (get $ct "required")) "false" -}}', '{{- if get $ct "required" -}}'),
    ("the default name follows the release", "templates/_helpers.tpl", "{{- $c := ", "{{- $c := printf \"%s-x\" .Release.Name | default "),
    ("two long names become one", "templates/_helpers.tpl", "($c | sha256sum | trunc 8)", '"x"'),
    ("a long name is cut elsewhere", "templates/_helpers.tpl", "trunc 231", "trunc 230"),
    ("the Job may read Secrets", "templates/auth-bridge-caller-token.yaml", "      - create\n", "      - create\n      - get\n"),
    ("the Job may change Secrets", "templates/auth-bridge-caller-token.yaml", "      - create\n", "      - create\n      - update\n      - patch\n      - delete\n"),
    ("the Job's account is mounted everywhere", "templates/auth-bridge-caller-token.yaml", "automountServiceAccountToken: false\n", ""),
    ("the Job's name doesn't follow its content", "templates/auth-bridge-caller-token.yaml", "| sha256sum | trunc 8", '| trunc 0 | default "x"'),
]


def main(chart):
    found = problems(chart)
    for p in found:
        print("FAIL:", p)
    missed = 0
    for what, path, old, new in FAULTS:
        with tempfile.TemporaryDirectory() as tmp:
            copy = os.path.join(tmp, "chart")
            shutil.copytree(chart, copy)
            target = os.path.join(copy, path)
            with open(target, encoding="utf-8") as f:
                text = f.read()
            if old not in text:
                print("FAIL: the planted fault has no place any more:", what)
                missed += 1
                continue
            with open(target, "w", encoding="utf-8") as f:
                f.write(text.replace(old, new))
            try:
                seen = problems(copy)
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                seen = []
                print("  the faulty copy broke instead:", type(exc).__name__, str(exc)[:200])
        print(("ok   " if seen else "FAIL ") + "planted: " + what + (" -> " + seen[0] if seen else " -> not found"))
        missed += not seen
    if found or missed:
        return 1
    print("the caller's token: required by default, off only on an explicit false, no value in the render")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
