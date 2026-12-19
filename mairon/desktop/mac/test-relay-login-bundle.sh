#!/bin/bash
set -euo pipefail
[[ $(uname -s) = Darwin ]] || exit 2
root=$(cd -- "$(dirname -- "$0")" && pwd -P)
work=$(mktemp -d "${TMPDIR:-/tmp}/mairon-login-fixture.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
swiftc -parse-as-library -o "$work/relay-login-test" "$root/RelayLoginBundle.swift" "$root/RelayLoginBundleTests.swift"
"$work/relay-login-test"
