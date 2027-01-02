#!/usr/bin/env python3
"""Behaviour test for the auth-bridge (helm/.../scripts/openstack-auth-proxy.py) against a fake Keystone.

Runs the real script as a subprocess (needs openstacksdk in the interpreter given by $PYTHON, default
this one) in front of an in-process fake Keystone whose admin password can be rotated, and asserts:

  1. readiness (/_bridge/ready) never depends on Keystone accepting the credentials;
  2. a password rotation that revokes tokens is answered with 503 + a clear error, after exactly ONE
     failed authentication - further requests do not reach Keystone (no lockout hammering) until the
     retry period passes, then exactly one retry;
  3. when the credential files change (a rotated Secret, as the kubelet updates a mounted volume), the
     next request rebuilds the session and succeeds, with no restart;
  4. /_bridge/auth reports ok / rejected;
  5. the same for clouds.yaml credentials, starting with a wrong password (the bridge must still start);
  6. the caller's token is required unless CALLER_TOKEN_REQUIRED is exactly `false`: no token, a wrong one or an empty one is
     answered with 401 and nothing reaches the upstream, any accepted token works, a changed token needs no restart, and
     without a usable token nobody gets in (Secret missing, empty, too short, or a published value);
  7. the caller's X-Openstack-Request-Id reaches OpenStack, also when the bridge signs in again, and nothing is sent without one;
  8. a path that doesn't begin with / is refused, and a caller that leaves inside a
     chunked body doesn't keep the bridge busy;
  9. a refused caller gets its answer whole, also with a large body, and is told that the connection ends (a controller that
     keeps it loses its next create on it);
 10. make-caller-token.py creates the Secret once, leaves an existing one as it is, and never prints the value.
Exit 0 = all green.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "helm", "openstack-keystone-operator-kog", "scripts", "openstack-auth-proxy.py")
MAKE_TOKEN = os.path.join(os.path.dirname(SCRIPT), "make-caller-token.py")
PYTHON = os.environ.get("PYTHON", sys.executable)
FAILS = []


def check(desc, cond, got=None):
    print(("  ok   " if cond else "  FAIL ") + desc + ("" if cond or got is None else f"   (got: {got})"))
    if not cond:
        FAILS.append(desc)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class FakeKeystone:
    def __init__(self):
        self.password = "p1"
        self.tokens = set()
        self.ok_auths = 0
        self.failed_auths = 0
        self.n = 0
        self.last_user = None
        self.seen = 0
        self.request_ids = []   # of every request but the sign-ins
        self.got_tokens = []    # every X-Auth-Token that arrived
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        ks = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def send(self, code, obj, headers=None):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Openstack-Request-Id", "req-of-openstack")
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def version(self):
                return {"id": "v3.14", "status": "stable", "updated": "2020-04-07T00:00:00Z",
                        "links": [{"rel": "self", "href": ks.base + "/v3/"}],
                        "media-types": [{"base": "application/json",
                                         "type": "application/vnd.openstack.identity-v3+json"}]}

            def do_GET(self):
                ks.seen += 1
                ks.got_tokens.append(self.headers.get("X-Auth-Token"))
                ks.request_ids.append(self.headers.get("X-Openstack-Request-Id"))
                path = self.path.split("?")[0].rstrip("/")
                if path == "":
                    return self.send(300, {"versions": {"values": [self.version()]}})
                if path == "/v3":
                    return self.send(200, {"version": self.version()})
                if self.headers.get("X-Auth-Token") not in ks.tokens:
                    return self.send(401, {"error": {"code": 401, "title": "Unauthorized",
                                                     "message": "The request you have made requires authentication."}})
                if path == "/v3/projects":
                    return self.send(200, {"projects": [{"id": "p-admin", "name": "admin"}]})
                return self.send(404, {"error": {"code": 404}})

            def do_POST(self):
                ks.seen += 1
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path.split("?")[0] != "/v3/auth/tokens":
                    ks.request_ids.append(self.headers.get("X-Openstack-Request-Id"))
                    return self.send(404, {})
                pw = body["auth"]["identity"]["password"]["user"]["password"]
                ks.last_user = body["auth"]["identity"]["password"]["user"].get("name")
                if pw != ks.password:
                    ks.failed_auths += 1
                    return self.send(401, {"error": {"code": 401, "title": "Unauthorized",
                                                     "message": "The request you have made requires authentication."}})
                ks.ok_auths += 1
                ks.n += 1
                tok = f"tok-{ks.n}"
                ks.tokens.add(tok)
                now = time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime())
                ep = [{"id": f"e-{i}", "interface": i, "region": "RegionOne", "region_id": "RegionOne",
                       "url": ks.base + "/v3"} for i in ("internal", "public", "admin")]
                self.send(201, {"token": {
                    "methods": ["password"], "expires_at": "2999-01-01T00:00:00.000000Z", "issued_at": now,
                    "user": {"id": "u-admin", "name": "admin", "domain": {"id": "default", "name": "Default"}},
                    "project": {"id": "p-admin", "name": "admin", "domain": {"id": "default", "name": "Default"}},
                    "roles": [{"id": "r-admin", "name": "admin"}],
                    "catalog": [{"id": "s-ks", "type": "identity", "name": "keystone", "endpoints": ep}]}},
                    {"X-Subject-Token": tok})

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def rotate(self, pw):
        self.password = pw
        self.tokens.clear()   # a password reset revokes the user's tokens


def get(port, path, token=None, method="GET", data=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    if token is not None:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def request_id(port, path, token, method, rid=None):
    """-> (status, the request id in the answer)"""
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b'{"a": 1}' if method == "POST" else None, method=method)
    req.add_header("Authorization", "Bearer " + token)
    if rid:
        req.add_header("X-Openstack-Request-Id", rid)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers.get("X-Openstack-Request-Id")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("X-Openstack-Request-Id")


def raw(port, data, seconds=10):
    """Send bytes as they are, then close the sending side. -> the answer's status line, "" for none, None when nothing comes in time."""
    with socket.create_connection(("127.0.0.1", port), timeout=seconds) as s:
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        try:
            return s.recv(65536).decode("latin-1").split("\r\n", 1)[0]
        except TimeoutError:
            return None


def refused(port, body, send):
    """POST with a wrong token on one connection. -> (the answer's head, seconds until the bridge closed), or what went wrong."""
    begin = time.monotonic()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=20) as s:
            s.sendall(f"POST /v3/projects HTTP/1.1\r\nHost: b\r\nAuthorization: Bearer wrong\r\nContent-Length: {body}\r\n\r\n".encode() + b"x" * send)
            got = b""
            while chunk := s.recv(65536):
                got += chunk
            return got.decode("latin-1").split("\r\n\r\n", 1)[0].lower(), time.monotonic() - begin
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}", time.monotonic() - begin


def start_bridge(env_extra, retry="3"):
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OS_", "CALLER_TOKEN"))}
    env.update({"LISTEN_PORT": str(port), "OS_INTERFACE": "internal", "SERVICE_TYPE": "identity",
                "CREDENTIAL_RETRY_SECONDS": retry}, **env_extra)
    p = subprocess.Popen([PYTHON, SCRIPT], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for _ in range(100):
        try:
            if get(port, "/_bridge/ready")[0] == 200:
                return p, port
        except Exception:
            pass
        if p.poll() is not None:
            sys.exit("bridge exited:\n" + p.stdout.read())
        time.sleep(0.1)
    p.kill()
    sys.exit("bridge did not start:\n" + p.stdout.read())


def write_secret_dir(d, ks, pw):
    """Mimic a kubelet Secret volume update: new ..data dir, atomic symlink swap, KEY -> ..data/KEY."""
    vals = {"OS_AUTH_URL": ks.base + "/v3", "OS_USERNAME": "admin", "OS_PASSWORD": pw, "OS_PROJECT_NAME": "admin",
            "OS_USER_DOMAIN_NAME": "Default", "OS_PROJECT_DOMAIN_NAME": "Default", "OS_IDENTITY_API_VERSION": "3",
            "OS_REGION_NAME": "RegionOne"}
    ts = os.path.join(d, f"..{time.time_ns()}")
    os.mkdir(ts)
    for k, v in vals.items():
        with open(os.path.join(ts, k), "w") as f:
            f.write(v)
    tmp = os.path.join(d, "..data_tmp")
    os.symlink(os.path.basename(ts), tmp)
    os.replace(tmp, os.path.join(d, "..data"))
    for k in vals:
        link = os.path.join(d, k)
        if not os.path.islink(link):
            os.symlink(os.path.join("..data", k), link)


def test_make_token(work):
    """make-caller-token.py against a stand-in API server."""
    print("make-caller-token.py")
    answers, got = [], []

    class Api(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            got.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(answers.pop(0))
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with open(os.path.join(work, "token"), "w") as f:
        f.write("sa-token")

    def run(*codes, attempts="3"):
        answers[:] = codes
        got.clear()
        env = dict(os.environ, SECRET_NAME="callers", NAMESPACE="ns", API_SERVER=f"http://127.0.0.1:{server.server_port}", SA_DIR=work,
                   ATTEMPTS=attempts, WAIT_SECONDS="0", SECRET_LABELS='{"a": "b"}')
        r = subprocess.run([PYTHON, "-I", MAKE_TOKEN], env=env, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr, [g[2]["stringData"]["token"] for g in got]
    rc, out, one = run(201)
    check("created: exit 0, one request", rc == 0 and len(one) == 1, (rc, out))
    check("the request makes the named Secret, key token", got and got[0][0] == "/api/v1/namespaces/ns/secrets"
          and got[0][1] == "Bearer sa-token" and got[0][2]["metadata"] == {"name": "callers", "labels": {"a": "b"}})
    rc, out2, two = run(201)
    check("the value is long enough and another one each time", len(one[0]) >= 32 and one != two)
    check("the value is not printed", one[0] not in out and two[0] not in out2)
    rc, out, n = run(409)
    check("the Secret exists: exit 0, one request, left as it is", rc == 0 and len(n) == 1 and "stays as it is" in out, (rc, out))
    rc, out, n = run(500, 201)
    check("a failed request is tried again", rc == 0 and len(n) == 2, (rc, out))
    rc, out, n = run(403, 403, 403)
    check("never created: exit 1 and the status is named", rc == 1 and len(n) == 3 and "403" in out, (rc, out))
    server.shutdown()


def main():
    ks = FakeKeystone()
    work = tempfile.mkdtemp(prefix="bridge-test-")
    procs = []
    try:
        print("openrc files (CRED_DIR)")
        cred = os.path.join(work, "openrc")
        os.mkdir(cred)
        write_secret_dir(cred, ks, "p1")
        p, port = start_bridge({"CRED_DIR": cred, "OS_CLOUD": "envvars", "CALLER_TOKEN_REQUIRED": "false"})
        procs.append(p)
        code, body = get(port, "/projects")
        check("proxied GET /projects -> 200 with the current password", code == 200 and body.get("projects"), (code, body))
        check("/_bridge/auth -> 200 ok", get(port, "/_bridge/auth")[0] == 200)

        ks.rotate("p2")
        f0 = ks.failed_auths
        code, body = get(port, "/projects")
        check("after the rotation: 503 with an auth-bridge error (not 502, not a network failure)",
              code == 503 and "rejected the credentials" in body.get("error_message", ""), (code, body))
        check("exactly one failed authentication so far", ks.failed_auths - f0 == 1, ks.failed_auths - f0)
        for _ in range(10):
            get(port, "/projects")
        check("10 more requests within the retry period: no further authentication (no lockout hammering)",
              ks.failed_auths - f0 == 1, ks.failed_auths - f0)
        code, st = get(port, "/_bridge/auth")
        check("/_bridge/auth -> 503 state rejected, still without calling Keystone",
              code == 503 and st.get("state") == "rejected" and ks.failed_auths - f0 == 1, (code, st))
        check("/_bridge/ready stays 200 while the credentials are rejected", get(port, "/_bridge/ready")[0] == 200)
        time.sleep(3.5)
        get(port, "/projects")
        check("after the retry period: exactly one more attempt", ks.failed_auths - f0 == 2, ks.failed_auths - f0)

        o0 = ks.ok_auths
        write_secret_dir(cred, ks, "p2")
        code, body = get(port, "/projects")
        check("Secret updated -> next request rebuilds the session and succeeds, no restart",
              code == 200 and ks.ok_auths - o0 == 1, (code, body, ks.ok_auths - o0))
        check("/_bridge/auth -> 200 ok again", get(port, "/_bridge/auth")[0] == 200)
        check("the bridge process never restarted", p.poll() is None)

        print("clouds.yaml (OS_CLIENT_CONFIG_FILE), starting with a wrong password")
        clouds = os.path.join(work, "clouds.yaml")

        def write_clouds(pw, user="admin"):
            with open(clouds + ".tmp", "w") as f:
                f.write("clouds:\n  openstack:\n    auth:\n"
                        f"      auth_url: {ks.base}/v3\n      username: {user}\n      password: {pw}\n"
                        "      project_name: admin\n      user_domain_name: Default\n      project_domain_name: Default\n"
                        "    region_name: RegionOne\n    identity_api_version: 3\n")
            os.replace(clouds + ".tmp", clouds)
        write_clouds("wrong")
        p2, port2 = start_bridge({"OS_CLIENT_CONFIG_FILE": clouds, "OS_CLOUD": "openstack", "CALLER_TOKEN_REQUIRED": "false"})
        procs.append(p2)
        check("starts and is ready despite rejected credentials", get(port2, "/_bridge/ready")[0] == 200)
        code, st = get(port2, "/_bridge/auth")
        check("/_bridge/auth -> 503 rejected", code == 503 and st.get("state") == "rejected", (code, st))
        write_clouds("p2")
        code, body = get(port2, "/projects")
        check("clouds.yaml fixed -> proxied request succeeds without a restart", code == 200, (code, body))
        # The old credentials still work here and their token is still valid: only the changed file can cause the new sign-in.
        write_clouds("p2", user="second")
        code, body = get(port2, "/projects")
        check("another user in clouds.yaml while the first one still works -> the next request signs in as the new user",
              code == 200 and ks.last_user == "second", (code, ks.last_user))

        print("the caller's token")
        callers = os.path.join(work, "callers")
        first, second = "first-" + "a1" * 20, "second-" + "b2" * 20

        def write_token(key, value):
            os.makedirs(callers, exist_ok=True)
            with open(os.path.join(callers, key), "w") as f:
                f.write(value)
        cloud_env = {"OS_CLIENT_CONFIG_FILE": clouds, "OS_CLOUD": "openstack"}
        p3, port3 = start_bridge(dict(cloud_env, CALLER_TOKEN_DIR=callers))
        procs.append(p3)
        seen = ks.seen
        check("no Secret: the bridge starts and is ready", get(port3, "/_bridge/ready")[0] == 200)
        codes = [get(port3, "/projects", t)[0] for t in (None, "", first)]
        check("no Secret: every caller gets 401", codes == [401] * 3, codes)
        write_token("empty", "")
        write_token("short", "x" * 31)
        published = ("unused-the-auth-bridge-sends-the-keystone-token", "auth-bridge-injects-the-real-one", "proxy-injects-real-token")
        for i, value in enumerate(published):
            write_token(f"published{i}", value)
        codes = [get(port3, "/projects", t)[0] for t in ("", "x" * 31, *published)]
        check("an empty, a too short and a published value are no tokens", codes == [401] * 5, codes)
        write_token("token", first + "\n")
        codes = [get(port3, "/projects", t)[0] for t in (None, "", "wrong", first[:-1], first + "2", first.upper())]
        codes += [get(port3, "/_bridge/auth")[0], get(port3, "/projects", "wrong", "POST", b'{"a": 1}')[0]]
        check("no, empty or wrong token -> 401, for every path and method", codes == [401] * 8, codes)
        check("none of them reached the upstream", ks.seen == seen, ks.seen - seen)
        check("the Secret made while the bridge runs is used: its token works, no restart", get(port3, "/projects", first)[0] == 200)
        check("/_bridge/auth works with it", get(port3, "/_bridge/auth", first)[0] == 200)
        rid = "req-0123abcd-0000-4000-8000-0123456789ab"
        ks.request_ids.clear()
        answer = request_id(port3, "/projects", first, "POST", rid)
        check("the caller's request id reaches OpenStack", ks.request_ids == [rid], ks.request_ids)
        check("the answer carries OpenStack's own request id", answer == (404, "req-of-openstack"), answer)
        ks.request_ids.clear()
        request_id(port3, "/projects", first, "POST")
        check("without a request id none is sent", ks.request_ids == [None], ks.request_ids)
        ks.request_ids.clear()
        ks.tokens.clear()
        answer = request_id(port3, "/projects", first, "GET", rid)
        check("signed in again after a 401: the repeated call keeps the request id", answer[0] == 200 and ks.request_ids.count(rid) == 2, (answer, ks.request_ids))
        ks.request_ids.clear()
        check("a refused caller's request id reaches nobody", request_id(port3, "/projects", "wrong", "POST", rid)[0] == 401 and not ks.request_ids, ks.request_ids)
        write_token("next", second)
        check("a second key is a second accepted token, no restart",
              [get(port3, "/projects", t)[0] for t in (first, second)] == [200, 200])
        write_token("token", "third-" + "c3" * 20)
        check("a changed token: the old one is refused, the others work, no restart",
              [get(port3, "/projects", t)[0] for t in (first, "third-" + "c3" * 20, second)] == [401, 200, 200])
        os.unlink(os.path.join(callers, "token"))
        check("a removed token is refused, the other one works",
              [get(port3, "/projects", t)[0] for t in ("third-" + "c3" * 20, second)] == [401, 200])
        shutil.rmtree(callers)
        check("the Secret is gone -> nobody gets in", get(port3, "/projects", second)[0] == 401)
        p3.terminate()
        out = p3.stdout.read()
        check("no token in the log", not any(t in out for t in (first[:12], second[:12], "x" * 31)))
        check("every published value is refused by name, also a short one",
              all(f"key published{i} holds a published value" in out for i in range(len(published))), out[-600:])
        check("the log says why nobody gets in", "every caller is refused" in out and "key short has fewer than 32" in out, out[-600:])
        for value in (None, "", "False", "0", "no"):
            p4, port4 = start_bridge(dict(cloud_env, CALLER_TOKEN_DIR=callers, **({} if value is None else {"CALLER_TOKEN_REQUIRED": value})))
            procs.append(p4)
            check(f"CALLER_TOKEN_REQUIRED {value!r} does not switch it off", get(port4, "/projects")[0] == 401)
            p4.terminate()
        p5, port5 = start_bridge(dict(cloud_env, CALLER_TOKEN_DIR=callers, CALLER_TOKEN_REQUIRED="false"))
        procs.append(p5)
        check("CALLER_TOKEN_REQUIRED false: no token is asked", get(port5, "/projects")[0] == 200)

        print("paths and bodies that are not what a controller sends")
        other = FakeKeystone()
        write_token("token", first)
        p6, port6 = start_bridge(dict(cloud_env, CALLER_TOKEN_DIR=callers, UPSTREAM_ENDPOINT=ks.base))
        procs.append(p6)
        auth = f"Host: b\r\nAuthorization: Bearer {first}\r\n"
        answer = raw(port6, f"GET /v3/projects HTTP/1.1\r\n{auth}\r\n".encode())
        check("control: the same raw request with a proper path -> 200", " 200 " in (answer or ""), answer)
        answer = raw(port6, f"GET @127.0.0.1:{other.port}/v3/projects HTTP/1.1\r\n{auth}\r\n".encode())
        check("a path that doesn't begin with / -> 400", " 400 " in (answer or ""), answer)
        check("nothing was sent to that host", other.seen == 0, f"{other.seen} requests, {sum(t in ks.tokens for t in other.got_tokens)} with OpenStack's token")
        answer = raw(port6, f"GET @127.0.0.1:{other.port}/v3/projects HTTP/1.1\r\nHost: b\r\n\r\n".encode())
        check("the same without a token -> 401", " 401 " in (answer or ""), answer)
        answer = raw(port6, f"POST /v3/projects HTTP/1.1\r\n{auth}Transfer-Encoding: chunked\r\n\r\n5\r\nab".encode())
        check("the caller leaves inside a chunked body: the bridge ends the request", answer is not None, "no end within 10 s")
        check("and goes on serving", get(port6, "/v3/projects", first)[0] == 200)
        other.server.shutdown()

        print("how a refused caller's connection ends")
        head, _ = refused(port6, 20, 20)
        check("the 401 says that the connection ends", " 401 " in head and "\r\nconnection: close" in head, head)
        size = 16 * 1024 * 1024
        head, _ = refused(port6, size, size)
        check("a caller that sends 16 MiB before it reads still gets the 401", " 401 " in head, head)
        head, took = refused(port6, 20, 0)
        check("a caller that never sends its body gets the 401 and keeps nothing busy", " 401 " in head and took < 15, (head, took))
        check("and the bridge goes on serving", get(port6, "/v3/projects", first)[0] == 200)
        test_make_token(work)
    finally:
        for p in procs:
            p.terminate()
        ks.server.shutdown()
        shutil.rmtree(work, ignore_errors=True)
    print()
    if FAILS:
        print(f"AUTH-BRIDGE TESTS FAILED: {len(FAILS)}")
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL AUTH-BRIDGE TESTS PASSED")


if __name__ == "__main__":
    main()
