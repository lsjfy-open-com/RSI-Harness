# Guest image for the node checks (`rsi_harness.node`): CPython 3.12 on Debian, the `rsi_harness`
# package, one synthetic database, and nothing else.
#
# Build from platform/, with a staging directory as the context (scripts/node_docker.sh does it):
#   docker build -f recipes/guest/Dockerfile -t rsi-node-telecom:local <context>
# The context must contain `rsi_harness/` and `guest/telecom.sqlite`.
#
# This is NOT the L4 build pipeline (STATUS.md: unimplemented). It is the smallest image that can
# run the blind fixture of `rsi_harness.node.guest_runner`: no model client, no customer
# dependencies, no toolkits, and it runs as root inside the sandbox. The base image is pulled from
# the ECR mirror of the Docker official images to stay clear of Docker Hub's rate limit.
#
# The base is pinned by digest: the multi-arch index of python:3.12-slim-bookworm on that mirror,
# looked up 2026-11-30. A tag moves; two runs built from the same commit should not get different
# base layers. To move it, look up the new index digest and change this line in its own commit.

FROM public.ecr.aws/docker/library/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONPATH=/opt/rsi \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY rsi_harness /opt/rsi/rsi_harness
COPY guest/telecom.sqlite /opt/rsi/data/telecom.sqlite

# `runner.SandboxedWorkload` starts its guest runner here; without a workspace asset nothing is
# mounted over it, so the directory has to exist in the image.
WORKDIR /work

# The image is not built if it cannot run one rollout against the bundled database.
RUN python3 -m rsi_harness.node.guest_runner --self-test --db /opt/rsi/data/telecom.sqlite
