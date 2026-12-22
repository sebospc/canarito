#!/bin/sh
# check_no_ddp.sh APP|XCARCHIVE: fails if the build, or the project it comes from, holds any of the agent-ddp library.
# tools/testflight.sh runs it on what it is about to upload. tools/ddp_app.sh runs it on a build that has the library,
# where it must fail: a check that finds nothing there would prove nothing here.
set -eu
built=${1:?which .app or .xcarchive}
ios=$(cd "$(dirname "$0")/.." && pwd)
[ -d "$built" ] && [ -n "$(find "$built" -name Info.plist | head -1)" ] || { echo "STOP: no build at $built"; exit 2; }
code=0
found=$(LC_ALL=C grep -rliE 'agent-?ddp' "$built" "$ios/project.yml" "$ios/Canarito.xcodeproj" "$ios/CanaritoCore/Package.swift") || code=$?
[ "$code" -le 1 ] || { echo "STOP: could not read all of $built"; exit 2; }
[ -z "$found" ] || { echo "STOP: agent-ddp is in:"; echo "$found"; exit 1; }
echo "no agent-ddp in $(basename "$built")"
