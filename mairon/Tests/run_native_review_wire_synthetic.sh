#!/bin/bash
set -euo pipefail

repo_root="$(cd "$(dirname "$0")/../.." && pwd)"
# This harness is used on the isolated hosted macOS test runner. It creates
# only a private synthetic fixture; never reads the user's Messages database.
umask 077
scratch_dir="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/mairon-native-review-wire.XXXXXX")"
trap 'rm -rf "$scratch_dir"' EXIT
export MAIRON_TEST_NATIVE_REVIEW_FIXTURE_DIR="$scratch_dir"

cargo +1.89.0 test --locked --manifest-path "$repo_root/mairon/runtime/Cargo.toml" \
  chat_relay::native_history::tests::negotiated_review_receiver_revalidates_scope_and_native_revision_without_stock_authority \
  -- --exact --nocapture
# A mistyped/filtered test must not silently succeed with zero fixtures.
for name in accepted idle empty legacy; do
  test -s "$scratch_dir/$name.json"
  test -s "$scratch_dir/$name.sha256"
done

swift test --package-path "$repo_root/mairon" 2>&1 | tee "$scratch_dir/swift.log"
# Do not accept a missing/skipped Swift consumer. It verifies each SHA-256
# against the digest written by Rust before decoding those original bytes.
for name in accepted idle empty legacy; do
  digest="$(cat "$scratch_dir/$name.sha256")"
  grep -F "swift-native-review-fixture $name bytes=" "$scratch_dir/swift.log" | grep -Fq "sha256=$digest"
done
