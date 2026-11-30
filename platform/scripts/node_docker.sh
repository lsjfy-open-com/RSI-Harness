#!/bin/sh
# node_docker.sh - run the Docker provider's node check on a throwaway Linux node.
#
# Needs: Linux, Docker, passwordless sudo. The RSI-Infra platform refuses every mutation unless
# the process runs as root, so the check itself runs under sudo; nothing else here does.
# Does: fetch the RSI-Infra platform package (sha256 pinned below), build the synthetic dataset,
# stage a build context, build the guest image, run `rsi_harness.node.docker_check`, print its report.
#
# Usage:   sh scripts/node_docker.sh            (from anywhere; it cd's to platform/)
# Env:     WORK=<dir>      where to put everything (default: a new directory under /tmp)
#          IMAGE=<tag>     guest image tag (default rsi-node-telecom:local)
#          REPEAT=N CONCURRENCY=N   passed to the check
# Exit:    the check's exit status: 0 every check passed, 1 at least one failed; 2 a precondition
#          is missing or a setup step failed.
#
# STATE: 已在节点上验证 (2026-11-30, GitHub-hosted x86 runner, CI job "node check - Docker provider").

set -eu

cd "$(dirname "$0")/.."

PLATFORM_ZIP=RSI_Sandbox_Platform_v0.4.1_Compat_Upgrade.zip
PLATFORM_URL="https://media.githubusercontent.com/media/lsjfy-open-com/RSI-Infra/main/$PLATFORM_ZIP"
# sha256 of the zip, taken from the local copy of the LFS object (2026-11-30). A different file is refused.
PLATFORM_SHA256=cabe9826175d37e51df2ca12cfcbd9e5c52180454087fad725e35e84f63e9f46
PLATFORM_DIR_NAME=incoming-v0.4.1

WORK=${WORK:-$(mktemp -d /tmp/rsi-node-docker.XXXXXX)}
IMAGE=${IMAGE:-rsi-node-telecom:local}
REPEAT=${REPEAT:-30}
CONCURRENCY=${CONCURRENCY:-8}
PYTHON=${PYTHON:-.venv/bin/python}
case "$PYTHON" in /*) PYTHON_ABS=$PYTHON ;; *) PYTHON_ABS="$PWD/$PYTHON" ;; esac

say() { echo "node_docker: $*"; }
die() { echo "node_docker: $*" >&2; exit 2; }

say "work directory: $WORK"

[ "$(uname -s)" = "Linux" ] || die "needs a Linux node"
command -v docker >/dev/null 2>&1 || die "docker is not on PATH"
sudo -n true 2>/dev/null || die "passwordless sudo is required: the RSI-Infra platform refuses mutations unless euid is 0"
[ -x "$PYTHON" ] || die "no Python at $PYTHON (run: uv venv --python 3.12 .venv)"
export PYTHONPATH="$PWD"

say "fetching the RSI-Infra platform package"
mkdir -p "$WORK/infra"
curl -fsSL --retry 3 -o "$WORK/infra/$PLATFORM_ZIP" "$PLATFORM_URL"
actual=$(sha256sum "$WORK/infra/$PLATFORM_ZIP" | cut -d' ' -f1)
[ "$actual" = "$PLATFORM_SHA256" ] || die "unexpected sha256 for $PLATFORM_ZIP: $actual"
unzip -q -o "$WORK/infra/$PLATFORM_ZIP" -d "$WORK/infra/unpacked"
PLATFORM_DIR="$WORK/infra/unpacked/RSI_Sandbox_Platform_v0.4.1_Compat_Upgrade/$PLATFORM_DIR_NAME"
[ -f "$PLATFORM_DIR/sandbox_platform/__init__.py" ] || die "no sandbox_platform package in the zip"

say "building the synthetic dataset (small preset)"
mkdir -p "$WORK/dataset"
"$PYTHON" -m rsi_harness.cli dataset --out "$WORK/dataset" --preset small >/dev/null

say "staging the build context and building $IMAGE"
CONTEXT="$WORK/context"
rm -rf "$CONTEXT"
mkdir -p "$CONTEXT/guest"
cp -R rsi_harness "$CONTEXT/rsi_harness"
find "$CONTEXT" -name __pycache__ -type d -prune -exec rm -rf {} +
cp "$WORK/dataset/telecom.sqlite" "$CONTEXT/guest/telecom.sqlite"

# The base image's digest is the one in recipes/guest/Dockerfile; only the registry is tried in turn.
# Both registries serve the same bytes for that digest, so a fallback changes where the base comes
# from, not what it is. A registry that answers `toomanyrequests` is retried once after a pause.
BASE_DIGEST=sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
grep -q "ARG BASE=.*@$BASE_DIGEST\$" recipes/guest/Dockerfile || die "recipes/guest/Dockerfile and this script disagree on the base digest"
built=0
for registry in public.ecr.aws/docker/library docker.io/library; do
  for attempt in 1 2; do
    say "docker build: base from $registry (attempt $attempt)"
    if docker build -q -f recipes/guest/Dockerfile --build-arg "BASE=$registry/python:3.12-slim-bookworm@$BASE_DIGEST" -t "$IMAGE" "$CONTEXT"; then
      built=1
      break 2
    fi
    [ "$attempt" -lt 2 ] && sleep 20
  done
done
[ "$built" -eq 1 ] || die "could not build $IMAGE from either registry"

say "running the node check as root (repeat=$REPEAT, concurrency=$CONCURRENCY)"
set +e
sudo -n env PATH="$PATH" PYTHONPATH="$PWD" "$PYTHON_ABS" -m rsi_harness.node.docker_check \
    --platform-dir "$PLATFORM_DIR" --state-root "$WORK/state" --image "$IMAGE" --dataset "$WORK/dataset" \
    --repeat "$REPEAT" --concurrency "$CONCURRENCY" --output "$WORK/report.json"
status=$?
set -e
say "the check exited $status (0 passed, 1 a check failed, 2 refused); report: $WORK/report.json"

# One line per check for the job summary, when there is one.
if [ -f "$WORK/report.json" ] && [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  "$PYTHON" -m rsi_harness.node.docker_check --summary "$WORK/report.json" >> "$GITHUB_STEP_SUMMARY"
fi

exit "$status"
