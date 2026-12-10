# A Linux machine for scripts/checkout.py and scripts/build.py linux-x64 / linux-arm64, for building the Linux
# natives from a Mac or any Docker host (CI uses the ubuntu-24.04 runners directly). The engine brings its own clang,
# sysroots, gn and ninja; this only needs what depot_tools and the hooks run.
#
#   docker build -t impeller-natives-linux -f docker/linux.Dockerfile docker
#   docker run --rm -v "$PWD:/n" -w /n impeller-natives-linux bash -c \
#     'python3 scripts/checkout.py --target desktop && python3 scripts/build.py linux-arm64'
#
# Use a separate copy of the repo from the one a Mac builds in: gclient keeps one CIPD root per checkout, and a sync
# on Linux swaps the Mac's host tools for Linux ones.
FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git python3 python3-venv xz-utils unzip zip pkg-config file lsb-release binutils \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*'
