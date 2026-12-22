#!/bin/sh
# ddp_app.sh OUT [release]: what an agent needs to look at the app with agent-ddp, all of it inside OUT.
#   OUT/ddp                       ddp 0.7.0 itself, checked against npm's published hash. No other ddp on the Mac is touched.
#   OUT/Canarito.app              a Debug simulator build with the library
# With `release`: an unsigned Release archive of the normal project, checked to hold none of the library. Nothing is sent.
set -eu
out=${1:?which folder}; mkdir -p "$out"; out=$(cd "$out" && pwd)
tools=$(cd "$(dirname "$0")" && pwd)
version=0.7.0
sha512=9335616e1543f05be19942b590b49b54e8d1fd1be66b2d88f98a94a4337de1262055b46d3d2c8fb4b6f3ea87e5fb015b300f7e1d5583ecf64596a2613fdd462b

if [ "${2:-}" = release ]; then
  xcodebuild -project "$tools/../Canarito.xcodeproj" -scheme Canarito -configuration Release -destination 'generic/platform=iOS' \
    -archivePath "$out/Release.xcarchive" -derivedDataPath "$out/release-dd" archive CODE_SIGNING_ALLOWED=NO
  exec "$tools/check_no_ddp.sh" "$out/Release.xcarchive"
fi

if [ "$("$out/ddp" version 2>/dev/null | cut -d' ' -f2)" != "$version" ]; then
  curl -fsSL -o "$out/ddp.tgz" "https://registry.npmjs.org/agent-ddp/-/agent-ddp-$version.tgz"
  echo "$sha512  $out/ddp.tgz" | shasum -a 512 -c -
  tar -xzOf "$out/ddp.tgz" package/bin/ddp-darwin-arm64 > "$out/ddp"
  chmod 755 "$out/ddp"
fi
"$out/ddp" version

# A copy of the commit, because xcodegen writes Info.plist and the entitlements next to the project it makes.
mkdir -p "$out/src"
git -C "$tools/../.." archive --format=tar HEAD:ios | tar -xf - -C "$out/src"
(cd "$out/src" && "${XCODEGEN:-xcodegen}" generate --spec project-ddp.yml)
xcodebuild -project "$out/src/CanaritoDDP.xcodeproj" -scheme Canarito -configuration Debug -destination 'generic/platform=iOS Simulator' \
  -derivedDataPath "$out/dd" build ARCHS=arm64 CODE_SIGN_IDENTITY=- CODE_SIGN_STYLE=Manual DEVELOPMENT_TEAM=
app="$out/dd/Build/Products/Debug-iphonesimulator/Canarito.app"
code=0; "$tools/check_no_ddp.sh" "$app" || code=$?
[ "$code" = 1 ] || { echo "STOP: check_no_ddp.sh does not see the library in a build that has it"; exit 1; }
ln -sfn "$app" "$out/Canarito.app"
echo "READY: $out/Canarito.app has the library, as it should"
