#!/usr/bin/env python3
"""Makes what the App Review demo server needs, in one private folder: its registration at the push relay, the demo
link with its QR, and the Worker's secrets. Prints file names only, because the link is a key.

    python3 demo/prepare.py ~/.canarito-demo

Run again, it keeps the registration and the link it already made. deploy/RUNBOOK.md section 10."""
import json
import secrets
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import appserver
import qr

SERVER_URL = "https://demo.canarito.app"
RELAY_URL = "https://relay.canarito.app"


def register(folder):
    # Cloudflare, in front of the relay, refuses Python's own User-Agent (403, error 1010).
    named_client = urllib.request.build_opener()
    named_client.addheaders = [("User-Agent", "canarito-demo")]
    return appserver.register_relay(folder, RELAY_URL, named_client.open)


def write_private(path, content):
    path.touch(mode=0o600)
    path.write_bytes(content)


def prepare(folder, register=register):
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)  # also when the folder was already there
    link_file = folder / "demo-link.txt"
    if link_file.exists():
        return
    relay = appserver.load_relay(folder) or register(folder)
    demo_secret = secrets.token_hex(16)
    link = appserver.pairing_url(SERVER_URL, demo_secret, relay)
    write_private(folder / "worker-secrets.json", json.dumps({
        "RELAY_SERVER_ID": relay.server_id, "RELAY_SERVER_KEY": relay.server_key,
        "DEMO_SECRET_HASH": appserver.sha(demo_secret)}).encode())
    write_private(folder / "demo-qr.png", qr.png(qr.encode(link)))
    # Last: its presence says the other files are complete.
    write_private(link_file, f"{link}\n".encode())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    target = Path(sys.argv[1]).expanduser()
    try:
        prepare(target)
    except appserver.RelayError as error:
        sys.exit(f"Could not register at the relay: {error}")
    print("\n".join(str(path) for path in sorted(target.iterdir())))
