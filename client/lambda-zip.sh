#!/bin/sh
# canarito-listener's Lambda zip (provided.al2023, x86_64, handler bootstrap): one file, bootstrap, the static
# musl release binary, with a fixed time and mode so the same binary always gives the same zip.
#     client/lambda-zip.sh [OUT]      OUT defaults to build/deploy/listener.zip (git-ignored)
# Refuses uncommitted changes in src/, Cargo.toml or Cargo.lock. Prints the binary's and the zip's sha256, the
# zip's CodeSha256 (base64, what Lambda shows) and the commit. Two clean builds give the same bytes (cn-31v.25).
set -eu
client=$(cd "$(dirname "$0")" && pwd)
out=$(realpath -m "${1:-$client/../build/deploy/listener.zip}")
if [ -n "$(git -C "$client" status --porcelain -- src Cargo.toml Cargo.lock)" ]; then
    echo "client/ has uncommitted changes; the zip must come from a commit" >&2
    exit 1
fi
CC_x86_64_unknown_linux_musl=${CC_x86_64_unknown_linux_musl:-gcc} \
    cargo build --release --locked --target x86_64-unknown-linux-musl --manifest-path "$client/Cargo.toml"
binary=${CARGO_TARGET_DIR:-$client/target}/x86_64-unknown-linux-musl/release/canarito-topic
python3 -I - "$binary" "$out" <<'PYTHON'
import base64, hashlib, pathlib, sys, zipfile
binary, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
out.parent.mkdir(parents=True, exist_ok=True)
info = zipfile.ZipInfo("bootstrap", (1980, 1, 1, 0, 0, 0))
info.external_attr = 0o100755 << 16
info.compress_type = zipfile.ZIP_DEFLATED
with zipfile.ZipFile(out, "w") as archive:
    archive.writestr(info, binary.read_bytes(), compresslevel=9)
print(hashlib.sha256(binary.read_bytes()).hexdigest(), "binary", binary)
digest = hashlib.sha256(out.read_bytes())
print(digest.hexdigest(), "zip", out, "CodeSha256", base64.b64encode(digest.digest()).decode())
PYTHON
echo "commit $(git -C "$client" rev-parse HEAD)"
