# ZDLibffi

[![CI](https://github.com/lynns-lab/ZDLibffi/actions/workflows/CI.yml/badge.svg)](https://github.com/lynns-lab/ZDLibffi/actions/workflows/CI.yml)

## Introduction

`ZDLibffi` packages [libffi v3.8.3](https://github.com/libffi/libffi/releases/tag/v3.8.3) for Apple platforms and supports modular imports.

## Installation

### Swift Package Manager

Add the dependency in your `Package.swift`:

```swift
dependencies: [
    .package(url: "https://github.com/lynns-lab/ZDLibffi.git", from: "0.383.1")
]
```

Or add it via Xcode: File → Add Package Dependencies, then enter the repository URL.

## CI

GitHub Actions builds the Swift package on pull requests and pushes to `main` or `master`. On pull requests and pushes to `main`, it also checks arm64 and arm64e code generation, verifies the watchOS arm64_32 closure and variadic argument layouts, and runs native call and callback tests.

### Running CI Locally

```bash
swift build
python3 scripts/test_pointer_authentication.py
```

With a toolchain that supports arm64e.x1, add `--architectures arm64 arm64e arm64e.x1` to check that slice's code generation too. Cross-compilation does not replace execution on supported hardware. `Tests/PointerAuthentication.c` can also be compiled with `ZD_TEST_NO_MAIN` and called from a signed device test host.

## One-Click Upgrade

Use the built-in script to upgrade libffi source and regenerate the xcframework:

```bash
./scripts/upgrade_libffi.sh --libffi-version 3.8.3
```

What this script does:

1. Downloads the official `libffi` release tarball.
2. Regenerates `Source/` headers and source files for modern Apple architectures.
3. Builds `XCFramework/ZDLibffi.xcframework`.
4. Updates the libffi version in the package metadata and `README.md`.

Options:

| Flag | Description |
|------|-------------|
| `--libffi-version` | Target libffi version (e.g. `3.8.3`) |
| `--skip-xcframework` | Skip the xcframework build step |

### Upgrade via CI

You can also upgrade without a local environment. Go to **Actions → Upgrade libffi → Run workflow**, enter the target version number (e.g. `3.8.3`), and a PR will be created automatically with:

- Regenerated `Source/` from the new release
- Updated libffi version references
- SPM build verification

## XCFramework

`ZDLibffi.xcframework` is no longer committed to the repository. You can build it locally or download it from a release.

### Build Locally

```bash
python3 scripts/build_xcframework.py \
  --source Source \
  --output XCFramework/ZDLibffi.xcframework \
  --build-dir build/xcframework
```

### Download from Release

Download `ZDLibffi.xcframework.zip` from [GitHub Releases](https://github.com/lynns-lab/ZDLibffi/releases). On a tag push, CI builds and publishes the archive after the SwiftPM build passes.

### Supported Slices

- iOS (device)
- iOS Simulator
- macOS
- Mac Catalyst
- tvOS (device)
- tvOS Simulator
- watchOS (device)
- watchOS Simulator
- visionOS (device)
- visionOS Simulator

## Author

faimin, fuxianchao@gmail.com

## Thanks

- [how to compile for iOS](https://github.com/libffi/libffi/issues/510#issuecomment-654689416)

## License

ZDLibffi is available under the MIT license. See the LICENSE file for more info.
