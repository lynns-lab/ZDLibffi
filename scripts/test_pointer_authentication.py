#!/usr/bin/env python3
"""Check arm64 ABI selection and run the libffi consumer on the current Mac."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

from prepare_libffi_source import patch_arm64_pointer_authentication


def run(*arguments, **kwargs):
    return subprocess.check_output(arguments, text=True, **kwargs)


def check_arm64_32(root, directory):
    sdk = run("xcrun", "--sdk", "watchos", "--show-sdk-path").strip()
    cc = ["xcrun", "--sdk", "watchos", "clang", "-target", "arm64_32-apple-watchos11.0",
          "-isysroot", sdk, "-I", str(root / "Source/include")]
    output = directory / "arm64_32.o"
    run(*cc, "-c", str(root / "Source/src/aarch64/sysv_arm64_32.S"), "-o", str(output))
    assembly = run("xcrun", "otool", "-tvV", str(output))
    trampoline = assembly.split("_ffi_closure_trampoline_table_page:\n", 1)[1]
    if not re.search(r"\bldp\s+w17, w16, \[x16\]", trampoline):
        raise RuntimeError("arm64_32 trampoline must load two 32-bit pointers")
    closure = assembly.split("_ffi_closure_SYSV:\n", 1)[1].split("\n_", 1)[0]
    if not (re.search(r"\bldp\s+w0, w1, \[x17, #(?:0x)?8\]", closure) and
            re.search(r"\bldr\s+w2, \[x17, #(?:0x10|16)\]", closure)):
        raise RuntimeError("arm64_32 closure loads must match the C fields at 8, 12 and 16")
    # Constant-fold the same stack allocator that ffi_call and the closure use.
    ir = run(*cc, "-I", str(root / "Source/src/aarch64"), "-O2", "-S", "-emit-llvm",
             "-x", "c", "-", "-o", "-", input="""
#include "ffi_arm64_32.c"
#include <stddef.h>
_Static_assert(offsetof(ffi_closure, cif) == 8 && offsetof(ffi_closure, fun) == 12 &&
               offsetof(ffi_closure, user_data) == 16, "arm64_32 closure layout");
unsigned second_offset(void) {
    char stack[16];
    struct arg_state state;
    arg_init(&state, sizeof(stack));
    state.allocating_variadic = 1;
    allocate_to_stack(&state, stack, _Alignof(int), sizeof(int));
    return (char *)allocate_to_stack(&state, stack, _Alignof(void *), sizeof(void *)) - stack;
}
""")
    if not re.search(r"@second_offset\(\)[^{]*\{\s*ret i32 4\b", ir):
        raise RuntimeError("arm64_32 variadic pointer must follow a 4-byte int at offset 4")
    print("arm64_32: closure and variadic stack layouts agree with watchOS")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--architectures", nargs="+", choices=["arm64", "arm64e", "arm64e.x1"],
                        default=["arm64", "arm64e"])
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    sdk = run("xcrun", "--sdk", "iphoneos", "--show-sdk-path").strip()
    with tempfile.TemporaryDirectory(prefix="zdlibffi-ptrauth-") as temporary:
        directory = Path(temporary)
        check_arm64_32(root, directory)
        # A source upgrade configures arm64 once; consumers later choose their ABI.
        regenerated = directory / "fficonfig.h"
        regenerated.write_text("/* Define if your compiler supports pointer authentication. */\n/* #undef HAVE_ARM64E_PTRAUTH */\n")
        patch_arm64_pointer_authentication(regenerated)
        for arch in arguments.architectures:
            cc = ["xcrun", "--sdk", "iphoneos", "clang", "-target", f"{arch}-apple-ios18.4", "-isysroot", sdk]
            for config in [root / "Source/include/fficonfig.h", regenerated]:
                for language in ["c", "assembler-with-cpp"]:
                    macros = run(*cc, "-x", language, "-E", "-dM", "-include", str(config), "-", input="")
                    enabled = "#define HAVE_ARM64E_PTRAUTH 1" in macros
                    if enabled != (arch != "arm64"):
                        raise RuntimeError(f"Incorrect {arch} {language} configuration in {config}")
            output = directory / f"{arch}.o"
            run(*cc, "-I", str(root / "Source/include"), "-c", str(root / "Source/src/aarch64/sysv_arm64.S"), "-o", str(output))
            assembly = run("xcrun", "otool", "-tvV", str(output))
            entry = assembly.split("_ffi_call_SYSV:\n", 1)[1].split("\n_", 1)[0]
            expected = r"\bblraaz\s+x9\b" if arch != "arm64" else r"\bblr\s+x9\b"
            if re.search(expected, entry) is None:
                raise RuntimeError(f"Wrong ffi_call_SYSV branch instruction for {arch}")
            closure = assembly.split("_ffi_closure_trampoline_table_page:\n", 1)[1]
            expected = r"\bbraaz\s+x16\b" if arch != "arm64" else r"\bbr\s+x16\b"
            if re.search(expected, closure) is None:
                raise RuntimeError(f"Wrong closure trampoline branch instruction for {arch}")
            # Enabling the macro also activates C paths in closure setup.
            for source in ["src/aarch64/ffi_arm64.c", "src/common/closures.c"]:
                run(*cc, "-I", str(root / "Source/include"), "-DUSE_DL_PREFIX=1", "-DHAVE_MORECORE=0",
                    "-fsyntax-only", str(root / "Source" / source))
            print(f"{arch}: C/assembly configuration and ffi_call_SYSV authentication agree")
        environment = dict(os.environ, SDKROOT=run("xcrun", "--sdk", "macosx", "--show-sdk-path").strip())
        scratch = root / ".build/pointer-authentication"
        build = ["xcrun", "swift", "build", "--package-path", str(root), "--scratch-path", str(scratch)]
        subprocess.check_call(build, env=environment)
        binary_directory = Path(run(*build, "--show-bin-path", env=environment).strip())
        consumer = directory / "consumer"
        run("xcrun", "--sdk", "macosx", "clang", "-I", str(root / "Source/include"),
            str(root / "Tests/PointerAuthentication.c"), str(binary_directory / "libZDLibffi.a"),
            "-o", str(consumer), env=environment)
        print(run(str(consumer)).strip())


if __name__ == "__main__":
    main()
