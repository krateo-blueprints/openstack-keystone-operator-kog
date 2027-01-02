#!/usr/bin/env python3
"""Create the Secret with the auth-bridge's caller token, once.

Runs as a Job. Its ServiceAccount may only CREATE Secrets in this namespace, so it can't read or change one: an
existing Secret of that name always stays as it is (the API server answers 409, which is a success here). The value is
made here and goes only into the API request: it is in no rendered manifest, no Helm record, no file and no log.

Env: SECRET_NAME, NAMESPACE, SECRET_LABELS (JSON), API_SERVER (default https://kubernetes.default.svc),
SA_DIR (default /var/run/secrets/kubernetes.io/serviceaccount), ATTEMPTS (default 30), WAIT_SECONDS (default 5).
"""
import json
import os
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.request

NAME = os.environ["SECRET_NAME"]
NAMESPACE = os.environ["NAMESPACE"]
API = os.environ.get("API_SERVER", "https://kubernetes.default.svc")
SA_DIR = os.environ.get("SA_DIR", "/var/run/secrets/kubernetes.io/serviceaccount")
ATTEMPTS = int(os.environ.get("ATTEMPTS", "30"))
WAIT_SECONDS = float(os.environ.get("WAIT_SECONDS", "5"))


def create():
    """-> HTTP status of the create request."""
    with open(os.path.join(SA_DIR, "token"), encoding="utf-8") as f:
        sa_token = f.read().strip()
    body = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": NAME, "labels": json.loads(os.environ.get("SECRET_LABELS", "{}"))},
            "stringData": {"token": secrets.token_urlsafe(48)}}
    req = urllib.request.Request(f"{API}/api/v1/namespaces/{NAMESPACE}/secrets", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + sa_token})
    context = ssl.create_default_context(cafile=os.path.join(SA_DIR, "ca.crt")) if API.startswith("https") else None
    try:
        with urllib.request.urlopen(req, timeout=20, context=context) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def main():
    for attempt in range(1, ATTEMPTS + 1):
        try:
            status = create()
        except OSError as exc:
            status = f"no answer ({exc})"
        if status == 201:
            print("the callers' token Secret is created", flush=True)
            return 0
        if status == 409:
            print("the callers' token Secret exists and stays as it is", flush=True)
            return 0
        print(f"attempt {attempt} of {ATTEMPTS}: the callers' token Secret is not created: {status}", flush=True)
        if attempt < ATTEMPTS:
            time.sleep(WAIT_SECONDS)
    return 1


if __name__ == "__main__":
    sys.exit(main())
