#!/usr/bin/env python3
"""Builds the Lambda zips of the shared server and the relay from one git commit, the same bytes every time.

    python3 deploy/build.py [COMMIT] [--out DIR]

COMMIT defaults to HEAD; the files are read from the commit itself (git show), never from the working tree, so
uncommitted changes cannot slip in. Each zip has a fixed file list in a fixed order, a fixed timestamp and fixed
permissions, plus `canarito-commit.txt` with the full commit id. It prints one line per zip: sha256 in hex, the
same in base64 (what Lambda shows as CodeSha256), size, path.

Then it smoke-tests each zip: unpacked into an empty folder, the handler module is imported in a fresh process
with the network off and boto3 / the AWS SDK not importable. That is what a cold start does before any event.

The listener's zip is built by the Rust side (client/), not here. See deploy/RUNBOOK.md.
"""
import argparse
import base64
import hashlib
import io
import pathlib
import subprocess
import sys
import tempfile
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent

# canarito-server and canarito-jobs (python3.13, handler lambda_app.handler): lambda_app and what it imports.
# catalogs is imported lazily by shared (the missed-quake check) and topic (the canary's world events).
SERVER = ("lambda_app.py", "shared.py", "aws_store.py", "appserver.py", "topic.py", "catalogs.py",
          "google_alert_areas.bin")
# canarito-relay (nodejs22.x, handler handler.handler). The AWS SDK v3 comes with the runtime.
RELAY = ("relay/handler.js", "relay/apns.js")

FIXED_TIME = (1980, 1, 1, 0, 0, 0)  # the earliest a zip can hold

PYTHON_SMOKE = """
import socket, sys
sys.path.insert(0, sys.argv[1])

def no_network(*args, **kwargs):
    raise OSError("network is off in the smoke test")
socket.socket.connect = socket.socket.connect_ex = no_network
socket.getaddrinfo = socket.create_connection = no_network

class NoAwsSdk:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("boto3", "botocore"):
            raise ImportError(name + " must not load before an event")
sys.meta_path.insert(0, NoAwsSdk())

import lambda_app
assert callable(lambda_app.handler) and lambda_app.APP is None
assert lambda_app.__file__.startswith(sys.argv[1]), lambda_app.__file__
import catalogs
assert [catalogs.google_alerts_at(*at) for at in ((4.71, -74.07), (35.68, 139.69))] == ["yes", "no"]
print("server ok")
"""

NODE_SMOKE = """
const Module = require("node:module");
const load = Module._load;
Module._load = function (request, ...rest) {
  if (request.startsWith("@aws-sdk/")) throw new Error(request + " must not load before an event");
  if (["node:net", "net", "node:dns", "dns"].includes(request)) throw new Error("network is off in the smoke test");
  return load.call(this, request, ...rest);
};
const relay = require(process.argv[1] + "/handler.js");
if (typeof relay.handler !== "function") throw new Error("no handler");
console.log("relay ok");
"""


def git(*arguments):
    return subprocess.run(["git", "-C", str(ROOT), *arguments], check=True, capture_output=True).stdout


def build(commit, files, strip_prefix=""):
    """The zip's bytes: `files` from `commit`, stored under their names without `strip_prefix`."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(path.removeprefix(strip_prefix), FIXED_TIME)
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, git("show", f"{commit}:{path}"), compresslevel=9)
        info = zipfile.ZipInfo("canarito-commit.txt", FIXED_TIME)
        info.external_attr = 0o100644 << 16
        archive.writestr(info, commit + "\n")
    return buffer.getvalue()


def smoke(zip_path, command):
    with tempfile.TemporaryDirectory() as folder:
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(folder)
        # An empty working directory and -I: nothing from this repo or the user's site-packages can be imported.
        result = subprocess.run([*command, folder], cwd=folder, capture_output=True, text=True, timeout=60)
    return result.returncode == 0, (result.stdout + result.stderr).strip()


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("commit", nargs="?", default="HEAD")
    parser.add_argument("--out", default=str(ROOT / "build" / "deploy"))
    options = parser.parse_args(arguments)
    commit = git("rev-parse", "--verify", f"{options.commit}^{{commit}}").decode().strip()
    out = pathlib.Path(options.out)
    out.mkdir(parents=True, exist_ok=True)
    failed = False
    for name, files, prefix, command in (
            ("server.zip", SERVER, "", [sys.executable, "-I", "-c", PYTHON_SMOKE]),
            ("relay.zip", RELAY, "relay/", ["node", "-e", NODE_SMOKE])):
        data = build(commit, files, prefix)
        path = out / name
        path.write_bytes(data)
        ok, said = smoke(path, command)
        failed |= not ok
        digest = hashlib.sha256(data)
        print(f"{digest.hexdigest()}  CodeSha256 {base64.b64encode(digest.digest()).decode()}  {len(data):>6} B  {path}  "
              f"smoke: {'ok' if ok else 'FAILED ' + said}")
    print(f"commit {commit}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
