# impeller-natives

Flutter's Impeller renderer as a standalone library (its C interop API, `impeller.h`) for every platform
[Platform.Maui.Impeller](https://github.com/shinyorg/mauiplatforms/tree/main/docs/impeller) runs on. It's built from
**upstream [flutter/flutter](https://github.com/flutter/flutter)** at the commit pinned in `flutter.lock.json`, plus
the patches in `patches/`.

| Target | Output |
|---|---|
| `osx-arm64`, `osx-x64` | `lib/libimpeller.dylib` (install name `@rpath/libimpeller.dylib`) |
| `ios` | `frameworks/ios/impeller.framework` (device) and `frameworks/iossimulator/impeller.framework` (arm64 + x64) |
| `linux-x64`, `linux-arm64` | `lib/libimpeller.so` (links only the C library: the same file serves X11 and Wayland) |
| `win-x64`, `win-arm64` | `lib/impeller.dll`, with ANGLE's `lib/libEGL.dll` and `lib/libGLESv2.dll` (OpenGL ES on Direct3D 11) from the same tree |
| `android-arm64`, `android-arm`, `android-x64` | `lib/libimpeller.so` |
| `browser-wasm` | `lib/libimpeller.a`, built with the Emscripten of .NET's wasm-tools workload so it links into a .NET app's `dotnet.native.wasm` |

Each archive also holds `include/impeller.h`, `include/impeller.hpp`, `licenses/` and `build-info.json`.

## Patches

| Patch | What it adds |
|---|---|
| `0001-interop-additions-and-ios-build` | `ImpellerFontFace` (a face of a font file, from bytes, with variation instances), `ImpellerGlyphBlob` (pre-shaped, positioned glyphs) and `ImpellerDisplayListBuilderDrawGlyphBlob`, for apps that shape text themselves (HarfBuzz); offscreen surfaces with pixel readback and their texture (`ImpellerSurfaceCreateOffscreenNew`, `ImpellerSurfaceGetTextureNew`, `ImpellerSurfaceReadPixels`); Metal texture import (`ImpellerTextureCreateWithMetalTextureNew`, BGRA8888); a root pass that honors `LoadAction::kLoad` (partial repaint into a preserved surface). `IMPELLER_VERSION_PATCH` becomes 2000. Also builds the interop library for iOS (upstream leaves it out) with the OpenGL ES and Vulkan-only parts of `impeller.cc` guarded. |
| `0002-wasm-static-interop-library` | A single-threaded wasm toolchain that builds the interop as a static library (wasm exceptions, as .NET's runtime links with), and the GLES3 shaders WebGL2 needs. |
| `0003-gles-context-adopt-thread` | `ImpellerContextGLESAdoptCurrentThread`: an OpenGL ES context made on one thread (where its shader pipelines compile) can be handed to the thread that draws. Platform.Maui.Impeller's Android host makes it in the background while MAUI starts. |

## Building locally

```bash
python3 scripts/checkout.py --target desktop     # or android / ios / web; clones depot_tools, syncs, applies patches/
python3 scripts/build.py osx-arm64               # release/impeller-local-osx-arm64.tar.gz
```

Linux targets build on Linux (`--target linux`): `linux-x64` is the engine's host build, so it needs an x64 machine (or
an amd64 container); `linux-arm64` builds on arm64 or x64. Neither needs a Wayland checkout: for host builds the
engine's gn script turns ANGLE's X11 and Wayland backends off. From a Mac, `docker/linux.Dockerfile` is a Linux machine
for both (`--platform linux/amd64` for x64), on a separate copy of the repo, since a gclient sync on Linux swaps the
Mac's host tools in the shared CIPD root.

Windows targets build on Windows (`--target windows`) with Visual Studio 2022's C++ tools (x64 and ARM64) and the
Windows SDK 10.0.22621 with its Debugging Tools (the engine pins that SDK version); the scripts set
`DEPOT_TOOLS_WIN_TOOLCHAIN=0` and find Visual Studio (Build Tools too) with vswhere. Built and checked in a Windows 11
ARM64 VM: `win-arm64` (about 1.5 hours there, under x64 emulation of the engine's clang); its `impeller.dll` imports only
KERNEL32, USER32 and SHLWAPI (no C runtime DLLs), and ANGLE's `libGLESv2.dll` only system DLLs (dxgi, D3D11 loaded at run time).

`browser-wasm` needs .NET 11 with `dotnet workload install wasm-tools`.

## Releases

The **Build Impeller** workflow builds every target and publishes a release tagged
`<flutter version>-<sha10>-p<patches hash8>` with a `SHA256SUMS` file. Platform.Maui.Impeller pins one release in
`eng/impeller/impeller.lock.json`.
