#!/usr/bin/env python3
"""Checks out the pinned upstream Flutter commit (flutter.lock.json) into ./flutter with its engine dependencies, and
applies patches/ in order.

    python3 scripts/checkout.py [--target android|web|ios|desktop|linux|windows]...

The checkout is shallow (no history). Re-running resets ./flutter to the pinned commit and applies the patches again.
--target adds the dependencies a target needs beyond the default (the Android SDK and NDK for android, nothing extra
for the rest: the web build uses .NET's Emscripten, see build.py). linux and windows are the same as desktop (the
host's own dependencies come with it); run them on that OS.
"""

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
FLUTTER = ROOT / "flutter"
DEPOT_TOOLS = ROOT / "toolchains" / "depot_tools"
DEPOT_TOOLS_URL = "https://chromium.googlesource.com/chromium/tools/depot_tools.git"


def resolve(args, env):
    """On Windows, depot_tools' commands are .bat files, which CreateProcess only finds with their extension."""
    args = [str(a) for a in args]
    if os.name == "nt":
        found = shutil.which(args[0], path=(env or os.environ).get("PATH"))
        if found:
            args[0] = found
    return args


def run(args, cwd=None, env=None):
    print("+ " + " ".join(str(a) for a in args), file=sys.stderr, flush=True)
    subprocess.run(resolve(args, env), cwd=cwd, env=env, check=True)


def tool_env():
    env = dict(os.environ)
    env["PATH"] = str(DEPOT_TOOLS) + os.pathsep + env.get("PATH", "")
    env["DEPOT_TOOLS_UPDATE"] = "0"
    env.setdefault("DEPOT_TOOLS_WIN_TOOLCHAIN", "0")
    return env


def ensure_depot_tools():
    if not DEPOT_TOOLS.exists():
        DEPOT_TOOLS.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", "--depth", "1", DEPOT_TOOLS_URL, DEPOT_TOOLS])
    # The first run of depot_tools fetches its own Python and writes python3_bin_reldir.txt.
    if not (DEPOT_TOOLS / "python3_bin_reldir.txt").exists():
        bootstrap = DEPOT_TOOLS / ("bootstrap\\win_tools.bat" if os.name == "nt" else "ensure_bootstrap")
        run([bootstrap], cwd=DEPOT_TOOLS, env=tool_env())


def checkout(lock):
    if not (FLUTTER / ".git").exists():
        FLUTTER.mkdir(parents=True, exist_ok=True)
        run(["git", "init", "-q"], cwd=FLUTTER)
        run(["git", "remote", "add", "origin", "https://github.com/{}.git".format(lock["repository"])], cwd=FLUTTER)
    run(["git", "fetch", "-q", "--depth", "1", "origin", lock["sha"]], cwd=FLUTTER)
    run(["git", "reset", "-q", "--hard", "FETCH_HEAD"], cwd=FLUTTER)
    run(["git", "clean", "-qfd", "--", "engine/src/flutter"], cwd=FLUTTER)


def write_gclient(targets):
    # Host-specific dependencies follow the machine (Linux sysroots on Linux, the Windows toolchain hooks on Windows).
    # The Fuchsia SDK, which Linux x64 machines would fetch by default, isn't needed for any target here.
    custom_vars = {"download_android_deps": "android" in targets, "download_emsdk": False,
                   "download_fuchsia_deps": False}
    solution = {
        "name": ".",
        "url": "https://github.com/flutter/flutter.git",
        "deps_file": "DEPS",
        "managed": False,
        "custom_deps": {},
        "custom_vars": custom_vars,
    }
    (FLUTTER / ".gclient").write_text("solutions = " + json.dumps([solution], indent=2)
                                      .replace("true", "True").replace("false", "False") + "\n")


def apply_patches():
    patches = sorted((ROOT / "patches").glob("*.patch"))
    for patch in patches:
        run(["git", "apply", "--whitespace=nowarn", patch], cwd=FLUTTER)
    print("applied {} patches".format(len(patches)), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", action="append", default=[], choices=["android", "web", "ios", "desktop", "linux", "windows"])
    parser.add_argument("--no-sync", action="store_true", help="skip gclient sync (dependencies already there)")
    args = parser.parse_args()

    lock = json.loads((ROOT / "flutter.lock.json").read_text())
    ensure_depot_tools()
    checkout(lock)
    write_gclient(args.target)
    if not args.no_sync:
        run(["gclient", "sync", "--no-history", "--shallow", "-j", "16"], cwd=FLUTTER, env=tool_env())
    apply_patches()


if __name__ == "__main__":
    main()
