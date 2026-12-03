#!/bin/sh
set -eu
umask 077
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$NHSA_SOURCE_ROOT/openchs/scripts:$NHSA_SOURCE_ROOT/openchs/tests:$NHSA_DEPS"
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0=safe.directory
export GIT_CONFIG_VALUE_0='*'
output="$NHSA_RUN_ROOT/build-$BUILD_NUMBER"
finish() {
  result=$?
  trap - EXIT
  if [ -f "$output/acceptance/suite-owner.json" ]; then
    "$NHSA_PYTHON" "$NHSA_SOURCE_ROOT/openchs/scripts/run_nhsa_test_suite.py" --output "$output/acceptance" --cleanup-only || result=1
  fi
  if [ -f "$output/ci-summary.json" ]; then
    cp "$output/ci-summary.json" "$WORKSPACE/ci-summary.json"
  fi
  exit "$result"
}
trap finish EXIT
"$NHSA_PYTHON" "$NHSA_SOURCE_ROOT/openchs/scripts/run_nhsa_ci.py" \
  --output "$output" --unicare "$NHSA_SOURCE_ROOT/unicare" \
  --image "$NHSA_DATA_IMAGE" --deps "$NHSA_DEPS"
