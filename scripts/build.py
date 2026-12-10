#!/usr/bin/env python3
"""Builds Impeller's interop library for one target from ./flutter (scripts/checkout.py first) and packages it as
release/impeller-<tag>-<target>.tar.gz: include/ (impeller.h, impeller.hpp), lib/ (or frameworks/ for ios),
licenses/ and build-info.json.

    python3 scripts/build.py <target> [--tag TAG] [--skip-build]

Targets: osx-arm64 osx-x64 ios linux-x64 linux-arm64 android-arm64 android-arm android-x64 browser-wasm.
linux-x64 and linux-arm64 build on a Linux machine of either architecture, the way Flutter's own Linux builds are
configured: linux-x64 is the engine's host build (no --linux, target x64) and linux-arm64 is --linux --linux-cpu arm64,
which the engine's gn script also treats as a host build. Both leave ANGLE's X11 and Wayland backends off (the gn
script sets angle_use_x11/angle_use_wayland to false for host builds: ANGLE is only needed for SwiftShader there), so
the graph needs no Wayland checkout, and libimpeller.so depends on no display server: GL comes through the host's
proc-address callback, so the same library runs under X11 and Wayland.
win-x64 and win-arm64 build on Windows (Visual Studio 2022 C++ tools, Windows SDK with Debugging Tools) and package
impeller.dll with ANGLE's libEGL.dll and libGLESv2.dll (OpenGL ES on Direct3D 11) built from the same tree.
"ios" builds the device slice and both simulator slices and packages impeller.framework for each
(frameworks/ios, frameworks/iossimulator). browser-wasm is a static library built with the Emscripten of .NET's
wasm-tools workload, so it links into a .NET app's dotnet.native.wasm.
"""

import argparse
import glob
import hashlib
import json
import os
import pathlib
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
FLUTTER = ROOT / "flutter"
ENGINE = FLUTTER / "engine" / "src"
INTEROP = ENGINE / "flutter" / "impeller" / "toolkit" / "interop"
DEPOT_TOOLS = ROOT / "toolchains" / "depot_tools"
WORK = ROOT / "work"
RELEASE = ROOT / "release"

SHARED = "flutter/impeller/toolkit/interop:shared_library"
COMMON_GN = ["--runtime-mode", "release", "--no-rbe", "--no-enable-unittests"]

# target -> (gn arguments, out directory, library file)
SLICES = {
    "osx-arm64": (["--mac", "--mac-cpu", "arm64"], "mac_release_arm64", "libimpeller.dylib"),
    "osx-x64": (["--mac", "--mac-cpu", "x64"], "mac_release_x64", "libimpeller.dylib"),
    "ios-arm64": (["--ios"], "ios_release_arm64", "libimpeller.dylib"),
    "iossimulator-arm64": (["--ios", "--simulator", "--simulator-cpu", "arm64"], "ios_release_sim_arm64", "libimpeller.dylib"),
    "iossimulator-x64": (["--ios", "--simulator", "--simulator-cpu", "x64"], "ios_release_sim_x64", "libimpeller.dylib"),
    "linux-x64": ([], "host_release", "libimpeller.so"),
    "linux-arm64": (["--linux", "--linux-cpu", "arm64"], "linux_release_arm64", "libimpeller.so"),
    "android-arm64": (["--android", "--android-cpu", "arm64"], "android_release_arm64", "libimpeller.so"),
    "android-arm": (["--android", "--android-cpu", "arm"], "android_release_arm", "libimpeller.so"),
    "android-x64": (["--android", "--android-cpu", "x64"], "android_release_x64", "libimpeller.so"),
}

# Windows: the engine's host builds (target x64 by default, --windows-cpu arm64), on a Windows machine with Visual
# Studio 2022's C++ tools and the Windows SDK (with its Debugging Tools). Besides impeller.dll, ANGLE's libEGL.dll and
# libGLESv2.dll from the same tree: Impeller's OpenGL ES backend on Direct3D 11, which also runs in VMs without Vulkan.
WINDOWS = {
    "win-x64": ([], "host_release"),
    "win-arm64": (["--windows-cpu", "arm64"], "host_release_arm64"),
}
WINDOWS_TARGETS = [SHARED, "flutter/third_party/angle:libEGL", "flutter/third_party/angle:libGLESv2"]
WINDOWS_LIBRARIES = ["impeller.dll", "libEGL.dll", "libGLESv2.dll"]

TARGETS = sorted(list(k for k in SLICES if not k.startswith("ios")) + list(WINDOWS) + ["ios", "browser-wasm"])

# The Emscripten of .NET's wasm-tools workload (the one apps link with).
DOTNET_EMSCRIPTEN = "6.0.2"
WASM_ARCHIVE = "impeller_interop/obj/flutter/impeller/toolkit/interop/libimpeller.a"


def resolve(args, env):
    """On Windows, depot_tools' commands are .bat files, which CreateProcess only finds with their extension."""
    args = [str(a) for a in args]
    if os.name == "nt":
        found = shutil.which(args[0], path=(env or os.environ).get("PATH"))
        if found:
            args[0] = found
    return args


def run(args, cwd=None, env=None, capture=False):
    print("+ " + " ".join(str(a) for a in args), file=sys.stderr, flush=True)
    result = subprocess.run(resolve(args, env), cwd=cwd, env=env, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout if capture else ""


def fail(message):
    sys.exit("error: " + message)


def visual_studio():
    """Visual Studio 2022's folder for the engine's toolchain script (GYP_MSVS_OVERRIDE_PATH), found with vswhere:
    the script only looks for the Community/Professional/Enterprise editions by name, not Build Tools."""
    vswhere = pathlib.Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not vswhere.exists():
        return None
    out = subprocess.run([str(vswhere), "-latest", "-products", "*", "-version", "[17.0,18.0)",
                          "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
                         capture_output=True, text=True).stdout.strip()
    return out.splitlines()[0] if out else None


def tool_env(extra=None):
    env = dict(os.environ)
    env["PATH"] = str(DEPOT_TOOLS) + os.pathsep + env.get("PATH", "")
    env["DEPOT_TOOLS_UPDATE"] = "0"
    if os.name == "nt":
        env.setdefault("DEPOT_TOOLS_WIN_TOOLCHAIN", "0")
        env.setdefault("GYP_MSVS_VERSION", "2022")
        if "GYP_MSVS_OVERRIDE_PATH" not in env and visual_studio():
            env["GYP_MSVS_OVERRIDE_PATH"] = visual_studio()
    env.update(extra or {})
    return env


def host_tag():
    system = {"Darwin": "mac", "Linux": "linux", "Windows": "windows"}[platform.system()]
    machine = platform.machine().lower()
    return system + "-" + ("arm64" if machine in ("arm64", "aarch64") else "x64")


def llvm_tool(name):
    """An LLVM tool of the engine's clang for this machine; on Windows on ARM that's the x64 one (DEPS has no
    windows-arm64 clang, and x64 binaries run under emulation)."""
    buildtools = ENGINE / "flutter" / "buildtools"
    exe = name + (".exe" if os.name == "nt" else "")
    candidates = [buildtools / host_tag() / "clang" / "bin" / exe] + sorted(buildtools.glob("*/clang/bin/" + exe))
    return next((c for c in candidates if c.exists()), candidates[0])


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def gn_and_ninja(gn_args, out_name, target, env):
    targets = target if isinstance(target, list) else [target]
    run([sys.executable, ENGINE / "flutter" / "tools" / "gn"] + gn_args + COMMON_GN + ["--target-dir", out_name],
        cwd=ENGINE, env=env)
    jobs = ["-j", os.environ["IMPELLER_NINJA_JOBS"]] if os.environ.get("IMPELLER_NINJA_JOBS") else []
    run(["ninja", "-C", ENGINE / "out" / out_name] + jobs + targets, cwd=ENGINE, env=env)
    return ENGINE / "out" / out_name


# ── The header ──────────────────────────────────────────────────────────────

def header_functions():
    text = re.sub(r"//[^\n]*", "", (INTEROP / "impeller.h").read_text())
    return set(re.findall(r"IMPELLER_EXPORT[^;{]*?\b(Impeller[A-Za-z0-9]+)\s*\(", text))


def header_version():
    text = (INTEROP / "impeller.h").read_text()
    parts = [re.search(r"#define IMPELLER_VERSION_" + p + r"\s+(\d+)", text).group(1)
             for p in ("VARIANT", "MAJOR", "MINOR", "PATCH")]
    return ".".join(parts)


def exported(library):
    if library.suffix == ".a":
        out = run([llvm_tool("llvm-nm"), "--defined-only", "--extern-only", "--format=just-symbols", library],
                  capture=True)
    elif library.suffix == ".dylib" or library.suffix == "":
        out = run(["xcrun", "nm", "-gU", "-j", library], capture=True)
    elif library.suffix == ".dll":
        out = run([llvm_tool("llvm-readobj"), "--coff-exports", library], capture=True)
        out = "\n".join(re.findall(r"Name:\s*(\S+)", out))
    else:
        out = run([llvm_tool("llvm-nm"), "-D", "--defined-only", "--format=just-symbols", library], capture=True)
    return {s.strip().lstrip("_") for s in out.splitlines() if s.strip().lstrip("_").startswith("Impeller")}


# What a Linux libimpeller.so may link: the C library only. X11, Wayland, EGL or GL libraries here would tie it to one
# display server (GL comes through the host's proc-address callback, so one library serves X11 and Wayland).
LINUX_ALLOWED_NEEDED = {"libc.so.6", "libm.so.6", "libdl.so.2", "libpthread.so.0", "librt.so.1",
                        "ld-linux-x86-64.so.2", "ld-linux-aarch64.so.1"}


def check_linux_dependencies(library):
    out = run([llvm_tool("llvm-readelf"), "--dynamic-table", library], capture=True)
    needed = set(re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", out))
    extra = sorted(needed - LINUX_ALLOWED_NEEDED)
    if extra:
        fail("{} depends on more than the C library: {}".format(library.name, extra))
    print("{} needs only {}".format(library.name, ", ".join(sorted(needed))), file=sys.stderr)


def check_exports(library):
    declared, found = header_functions(), exported(library)
    missing = sorted(declared - found)
    if missing:
        fail("{} lacks functions of impeller.h: {}".format(library.name, missing))
    return len(declared)


# ── Builds ──────────────────────────────────────────────────────────────────

def build_slice(name, skip):
    gn_args, out_name, library = SLICES[name]
    out = ENGINE / "out" / out_name
    if not skip:
        out = gn_and_ninja(gn_args, out_name, SHARED, tool_env())
    return out / library


def dotnet_pack(kind, required=True):
    """A .NET Emscripten workload pack's tools folder (None when it's missing and not required)."""
    host = {"Darwin": "osx", "Linux": "linux", "Windows": "win"}[platform.system()] + "-" + host_tag().split("-")[1]
    name = "Microsoft.NET.Runtime.Emscripten.{}.{}.{}".format(DOTNET_EMSCRIPTEN, kind, host)
    roots = [os.environ.get("DOTNET_ROOT"), str(pathlib.Path.home() / ".dotnet"), "/usr/local/share/dotnet",
             "/usr/share/dotnet"]
    for root in [r for r in roots if r]:
        found = sorted(glob.glob(os.path.join(root, "packs", name, "*", "tools")))
        if found:
            return pathlib.Path(found[-1])
    if not required:
        return None
    fail(name + " not found: install .NET's workload (dotnet workload install wasm-tools)")


def dotnet_emsdk():
    """An emsdk-shaped folder (upstream/emscripten, upstream/bin, .emscripten) over .NET's Emscripten packs, for the
    engine's emsdk_dir, with a writable copy of the cache."""
    sdk, node, cache = dotnet_pack("Sdk"), dotnet_pack("Node"), dotnet_pack("Cache")
    root = ROOT / "toolchains" / ("emsdk-dotnet-" + DOTNET_EMSCRIPTEN)
    (root / "upstream").mkdir(parents=True, exist_ok=True)
    for link, target in (("emscripten", sdk / "emscripten"), ("bin", sdk / "bin")):
        path = root / "upstream" / link
        if path.is_symlink() or path.exists():
            path.unlink()
        path.symlink_to(target)
    if not (root / "cache").exists():
        shutil.copytree(cache / "emscripten" / "cache", root / "cache", symlinks=True)
    node_exe = sorted((node / "bin").glob("node*"))[0]
    (root / ".emscripten").write_text("LLVM_ROOT = {!r}\nBINARYEN_ROOT = {!r}\nNODE_JS = {!r}\nCACHE = {!r}\n".format(
        str(sdk / "bin"), str(sdk), str(node_exe), str(root / "cache")))
    # .NET ships a Python pack on macOS and Windows only; on Linux its Emscripten runs on the system python3.
    pack = dotnet_pack("Python", required=platform.system() != "Linux")
    python = sorted((pack / "bin").glob("python3*"))[0] if pack else pathlib.Path(shutil.which("python3"))
    return root, python


def build_wasm(skip):
    out = ENGINE / "out" / "wasm_release_impeller"
    if not skip:
        emsdk, python = dotnet_emsdk()
        env = tool_env({"EMSDK_PYTHON": str(python)})
        gn = ["--wasm", "--no-lto", "--gn-args", 'emsdk_dir="{}"'.format(emsdk.as_posix())]
        gn_and_ninja(gn, out.name, WASM_ARCHIVE, env)
    return out / WASM_ARCHIVE


# ── Packaging ───────────────────────────────────────────────────────────────

def strip(library, target):
    if target.startswith(("osx", "ios")):
        run(["xcrun", "strip", "-x", library])
    elif target != "browser-wasm" and not target.startswith("win"):
        run([llvm_tool("llvm-strip"), "--strip-unneeded", library])


def framework(dylib, destination, simulator):
    """impeller.framework around a dylib (install name @rpath/impeller.framework/impeller)."""
    bundle = destination / "impeller.framework"
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir(parents=True)
    binary = bundle / "impeller"
    shutil.copy2(dylib, binary)
    run(["xcrun", "install_name_tool", "-id", "@rpath/impeller.framework/impeller", binary])
    info = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleExecutable": "impeller",
        "CFBundleIdentifier": "org.shiny.impeller",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "impeller",
        "CFBundlePackageType": "FMWK",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1",
        "CFBundleSupportedPlatforms": ["iPhoneSimulator" if simulator else "iPhoneOS"],
        "MinimumOSVersion": "13.0",
    }
    with open(bundle / "Info.plist", "wb") as f:
        plistlib.dump(info, f)
    run(["codesign", "--force", "--sign", "-", bundle])
    return binary


def licenses(destination):
    folder = destination / "licenses"
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FLUTTER / "LICENSE", folder / "flutter-LICENSE")
    engine_license = ENGINE / "flutter" / "sky" / "packages" / "sky_engine" / "LICENSE"
    if engine_license.exists():
        shutil.copy2(engine_license, folder / "third-party-LICENSES")


def package(target, tag, payload):
    lock = json.loads((ROOT / "flutter.lock.json").read_text())
    name = "impeller-{}-{}".format(tag, target)
    work = WORK / target
    if work.exists():
        shutil.rmtree(work)
    (work / "include").mkdir(parents=True)
    for header in ("impeller.h", "impeller.hpp"):
        (work / "include" / header).write_bytes((INTEROP / header).read_bytes().replace(b"\r\n", b"\n"))
    checks = payload(work)
    licenses(work)
    patches = sorted(p.name for p in (ROOT / "patches").glob("*.patch"))
    info = {
        "target": target,
        "tag": tag,
        "flutter": lock,
        "patches": patches,
        "impellerVersion": header_version(),
        "headerSha256": sha256(work / "include" / "impeller.h"),
        "exports": checks,
    }
    (work / "build-info.json").write_text(json.dumps(info, indent=2) + "\n")
    RELEASE.mkdir(exist_ok=True)
    archive = RELEASE / (name + ".tar.gz")
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(work, arcname=name)
    print("{}  {:.1f} MB".format(archive.name, archive.stat().st_size / 1e6))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", choices=TARGETS)
    parser.add_argument("--tag", default="local")
    parser.add_argument("--skip-build", action="store_true", help="package what's already in out/")
    args = parser.parse_args()
    target, skip = args.target, args.skip_build

    if target == "ios":
        device = build_slice("ios-arm64", skip)
        simulators = [build_slice(s, skip) for s in ("iossimulator-arm64", "iossimulator-x64")]

        def payload(work):
            frameworks = work / "frameworks"
            device_binary = framework(device, frameworks / "ios", False)
            fat = WORK / "iossimulator-libimpeller.dylib"
            run(["xcrun", "lipo", "-create"] + simulators + ["-output", fat])
            simulator_binary = framework(fat, frameworks / "iossimulator", True)
            for binary in (device_binary, simulator_binary):
                strip(binary, target)
                run(["codesign", "--force", "--sign", "-", binary.parent])
            return check_exports(device_binary)
        package(target, args.tag, payload)
        return

    if target in WINDOWS:
        gn_args, out_name = WINDOWS[target]
        out = ENGINE / "out" / out_name
        if not skip:
            out = gn_and_ninja(gn_args, out_name, WINDOWS_TARGETS, tool_env({"DEPOT_TOOLS_WIN_TOOLCHAIN": "0"}))

        def windows_payload(work):
            (work / "lib").mkdir()
            for name in WINDOWS_LIBRARIES:
                shutil.copy2(out / name, work / "lib" / name)
            return check_exports(work / "lib" / "impeller.dll")
        package(target, args.tag, windows_payload)
        return

    library = build_wasm(skip) if target == "browser-wasm" else build_slice(target, skip)

    def payload(work):
        (work / "lib").mkdir()
        copy = work / "lib" / library.name
        shutil.copy2(library, copy)
        strip(copy, target)
        if target.startswith("osx"):
            run(["xcrun", "install_name_tool", "-id", "@rpath/libimpeller.dylib", copy])
            run(["codesign", "--force", "--sign", "-", copy])
        if target.startswith("linux"):
            check_linux_dependencies(copy)
        return check_exports(copy)
    package(target, args.tag, payload)


if __name__ == "__main__":
    main()
