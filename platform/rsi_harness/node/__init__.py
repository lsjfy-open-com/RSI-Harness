#!/usr/bin/env python3
"""Node-side pieces: what has to exist on a Linux node for the sandbox providers to run for real.

The providers in `rsi_harness.sandbox` are adapters. They talk to a platform object (Docker) or to
a VMM's API socket and an exec transport (Firecracker); they never start anything themselves.
Everything that has to be deployed next to them lives here, in one place:

- `platform_config`  an RSI-Infra v0.4.1 node config built from one state root (Docker).
- `guest_runner`     the program that runs INSIDE the guest and writes `result.json`.
- `docker_check`     the node check for the Docker provider: real platform, real daemon.
- `recipes/`         (under `platform/recipes/`) the guest image recipe.

Each module states its own status. Nothing here is needed to run the unit suite, and none of it
is imported by the evolution loop: a customer deployment supplies its own equivalents, or uses
these as the reference.
"""
