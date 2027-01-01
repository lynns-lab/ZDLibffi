#!/usr/bin/env python3

import argparse
import os
import shutil
import subprocess
from pathlib import Path


ARCH_CONFIGS = [
    {
        "name": "arm64",
        "suffix": "arm64",
        "sdk": "iphoneos",
        "target": "arm64-apple-ios",
        "version_min": "-miphoneos-version-min=10.0",
        "condition": "defined(__arm64__) && !defined(__ILP32__)",
        "wrap_prefix": "#if defined(__arm64__) && !defined(__ILP32__)\n\n",
        "wrap_suffix": "\n\n#endif\n",
    },
    {
        "name": "arm64_32",
        "suffix": "arm64_32",
        "sdk": "watchos",
        "target": "arm64_32-apple-watchos",
        "version_min": "-mwatchos-version-min=3.0",
        "condition": "defined(__arm64__) && defined(__ILP32__)",
        "wrap_prefix": "#if defined(__arm64__) && defined(__ILP32__)\n\n",
        "wrap_suffix": "\n\n#endif\n",
    },
    {
        "name": "x86_64",
        "suffix": "x86_64",
        "sdk": "iphonesimulator",
        "target": "x86_64-apple-ios-simulator",
        "configure_host": "x86_64-apple-darwin",
        "version_min": "-miphoneos-version-min=10.0",
        "condition": "defined(__x86_64__)",
        "wrap_prefix": "#ifdef __x86_64__\n\n",
        "wrap_suffix": "\n\n#endif\n",
    },
]

ARCH_BY_NAME = {entry["name"]: entry for entry in ARCH_CONFIGS}


def run(cmd, cwd=None, env=None):
    subprocess.check_call(cmd, cwd=cwd, env=env)


def copy_wrapped_file(src: Path, dst: Path, prefix: str, suffix: str):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open("r", encoding="utf-8") as src_file:
        data = src_file.read()
    with dst.open("w", encoding="utf-8") as dst_file:
        dst_file.write(prefix)
        dst_file.write(data)
        dst_file.write(suffix)


def write_selector_header(output_dir: Path, base_name: str, entries):
    file_path = output_dir / f"{base_name}.h"
    with file_path.open("w", encoding="utf-8") as header:
        for entry in entries:
            suffix = entry["suffix"]
            condition = entry["condition"]
            header.write(f"#if {condition}\n\n")
            header.write(f"#if __has_include(<{base_name}_{suffix}.h>)\n")
            header.write(f"#include <{base_name}_{suffix}.h>\n")
            header.write("#else\n")
            header.write(f"#include \"{base_name}_{suffix}.h\"\n")
            header.write("#endif\n\n\n")
            header.write("#endif\n")


def patch_include(header_path: Path, header_name: str):
    content = header_path.read_text(encoding="utf-8")
    needle = f"#include <{header_name}>"
    replacement = (
        f"#if __has_include(<{header_name}>)\n"
        f"#include <{header_name}>\n"
        f"#elif __has_include(<ZDLibffi/{header_name}>)\n"
        f"#include <ZDLibffi/{header_name}>\n"
        f"#else\n"
        f'#include "{header_name}"\n'
        f"#endif"
    )
    if needle in content:
        content = content.replace(needle, replacement, 1)
        header_path.write_text(content, encoding="utf-8")


def patch_arm64_pointer_authentication(header_path: Path):
    content = header_path.read_text(encoding="utf-8")
    original = "/* Define if your compiler supports pointer authentication. */\n/* #undef HAVE_ARM64E_PTRAUTH */"
    replacement = """/* This header is shared by arm64 and arm64e; select the ABI for each build,
   including assembler-with-cpp, rather than the source-generation host. */
#if __has_feature(ptrauth_calls)
#define HAVE_ARM64E_PTRAUTH 1
#endif"""
    if original not in content:
        raise ValueError("Review the regenerated HAVE_ARM64E_PTRAUTH configuration before updating Source/")
    header_path.write_text(content.replace(original, replacement, 1), encoding="utf-8")


def patch_trampoline_declaration(source_path: Path):
    content = source_path.read_text(encoding="utf-8")
    original = "extern void *ffi_closure_trampoline_table_page;"
    replacement = """/* The assembly label is executable code. A function declaration supplies the
   signature consumed by the arm64e authentication below. */
extern void ffi_closure_trampoline_table_page (void);"""
    if original not in content:
        raise ValueError("Review the regenerated closure trampoline declaration before updating Source/")
    source_path.write_text(content.replace(original, replacement, 1), encoding="utf-8")


def patch_arm64_trampoline_branch(source_path: Path):
    content = source_path.read_text(encoding="utf-8")
    original = "    ldp x17, x16, [x16]\n    br x16"
    replacement = """    ldp x17, x16, [x16]
    /* config[1] is a generic function pointer, signed on arm64e. */
    BRANCH_TO_REG x16"""
    if original not in content:
        raise ValueError("Review the regenerated arm64 closure trampoline branch before updating Source/")
    source_path.write_text(content.replace(original, replacement, 1), encoding="utf-8")


def patch_apple_abi(output_dir: Path):
    def replace(path, old, new):
        content = path.read_text(encoding="utf-8")
        if content.count(old) != 1:
            raise ValueError(f"Review the regenerated Apple ABI in {path} before updating Source/")
        path.write_text(content.replace(old, new), encoding="utf-8")

    for arch in ("arm64", "arm64_32"):
        source = output_dir / f"src/aarch64/ffi_{arch}.c"
        old = "  return candidate * 4 + (4 - count);"
        replace(source, old, """  /* Apple Clang excludes four-byte vectors from HVAs. Padding also
     prevents an aggregate from occupying consecutive FP registers.  */
  if ((kind == -4 && ty->type == FFI_TYPE_STRUCT)
      || size != (size_t) count * (4u << (candidate - FFI_TYPE_FLOAT)))
    return 0;

""" + old)

        replace(source, "  if (size < 4 || size > 64)",
                "  if (size < 4 || size > 64 || (ty->type == FFI_TYPE_VECTOR && size < 8))")
        replace(source, "      flags = is_vfp_type (rtype);",
                """      /* A four-byte vector argument uses a W register, but its
         result uses an S register.  */
      flags = (rtype->type == FFI_TYPE_VECTOR && rtype->size == 4)
        ? AARCH64_RET_S1 : is_vfp_type (rtype);""")
        replace(source, "  alignment = FFI_ALIGN (alignment, sizeof (void *));",
                """  /* Darwin passes a standalone narrow vector like a 32-bit integer.  */
  if (ty->type == FFI_TYPE_VECTOR && size < 8)
    return allocate_to_stack (state, stack, 4, 4);
  alignment = FFI_ALIGN (alignment, sizeof (void *));""")
    x86 = output_dir / "src/x86/ffi64_x86_64.c"
    replace(x86,
            "if (ty->size == 8 && ty->elements[0]->type != FFI_TYPE_DOUBLE)",
            "if (ty->size == 8 && ty->elements && ty->elements[0]\n"
            "          && ty->elements[0]->type != FFI_TYPE_DOUBLE)")
    replace(x86, "type_unsupported (ffi_type *ty, unsigned *visits_left)",
            "type_unsupported (ffi_type *ty, unsigned *visits_left, unsigned depth)")
    replace(x86, """    for (p = ty->elements; *p != NULL; p++)
      if (type_unsupported (*p, visits_left))
\treturn 1;""", """    {
      if (depth >= FFI_MAX_AGGREGATE_NESTING)
\treturn 1;
      for (p = ty->elements; *p != NULL; p++)
\tif (type_unsupported (*p, visits_left, depth + 1))
\t  return 1;
    }""")
    replace(x86, "return type_unsupported (ty, &visits_left);",
            "return type_unsupported (ty, &visits_left, 0);")

    # A nonzero size tells the next cif that every member was laid out.
    prep = output_dir / "src/common/prep_cif.c"
    content = prep.read_text(encoding="utf-8")
    start = content.index("  arg->size = 0;", content.index("initialize_aggregate_1 ("))
    end = content.index("\n}", start)
    body = content[start:end]
    replace(prep, body, body.replace("arg->size", "size").replace("arg->alignment", "alignment"))
    replace(prep, "  size = 0;\n  alignment = 0;",
            "  size_t size = 0;\n  unsigned short alignment = 0;")
    replace(prep, """  if (size == 0 || size > FFI_MAX_TYPE_SIZE)
    return FFI_BAD_TYPEDEF;
  else
    return FFI_OK;""", """  if (size == 0 || size > FFI_MAX_TYPE_SIZE)
    return FFI_BAD_TYPEDEF;

  arg->alignment = alignment;
  arg->size = size;
  return FFI_OK;""")

    closures = output_dir / "src/common/closures.c"
    replace(closures, "#define USE_LOCKS 1", """/* Earlier pthread_atfork handlers can allocate or free closures on the
   forking thread while our prepare handler holds both locks.  */
#define USE_LOCKS 1
#define USE_SPIN_LOCKS 0
#define USE_RECURSIVE_LOCKS 1""")
    replace(closures, "open_temp_exec_file_mutex = PTHREAD_MUTEX_INITIALIZER;",
            "open_temp_exec_file_mutex = PTHREAD_RECURSIVE_MUTEX_INITIALIZER;")
    replace(closures, "execfd_is_ours (void)\n{", "same_file (int fd, dev_t device, ino_t inode)\n{")
    replace(closures, """return (fstat (execfd, &st) == 0
\t  && st.st_dev == execfd_dev
\t  && st.st_ino == execfd_ino);""", """return fstat (fd, &st) == 0 && st.st_dev == device && st.st_ino == inode;
}

static int
execfd_is_ours (void)
{
  return same_file (execfd, execfd_dev, execfd_ino);""")
    replace(closures, "static int dlmmap_fork_fd = -1;", """static int dlmmap_fork_fd = -1;
static struct stat dlmmap_fork_file;

/* Another prepare handler may close or reuse the temporary descriptor.  */
static int
dlmmap_fork_has_file (void)
{
  return dlmmap_fork_fd != -1
         && same_file (dlmmap_fork_fd, dlmmap_fork_file.st_dev,
                      dlmmap_fork_file.st_ino);
}""")
    replace(closures, "  if (dlmmap_fork_fd != -1)\n    close (dlmmap_fork_fd);",
            "  if (dlmmap_fork_has_file ())\n    close (dlmmap_fork_fd);")
    replace(closures, """The copy is made before the fork
   with the allocator locked, because the parent may change the shared
   pages as soon as fork () returns, and because creating the file is not
   async-signal-safe.  */""", """Darwin copies the views at fork, after all
   prepare handlers have run. Create the file before the fork, then fill
   it in the child from its own copy of the final allocator state.  */
#include <mach/vm_inherit.h>

static void *
dlmmap_view (void *start, size_t length, int prot, int flags, int fd, off_t offset)
{
  void *view = mmap (start, length, prot, flags, fd, offset);
  if (view != MAP_FAILED && minherit (view, length, VM_INHERIT_COPY) != 0)
    {
      munmap (view, length);
      return MAP_FAILED;
    }
  return view;
}""")
    replace(closures, """/* Write every recorded segment to FD, and check that FD can be mapped
   for execution.  */""", "/* Write the child's inherited segments to its new file.  */")
    replace(closures, "  size_t i;\n  void *probe;", "  size_t i;")
    replace(closures, "  probe = mmap (NULL, malloc_getpagesize,", """  return 0;
}

static int
dlmmap_fork_probe (int fd)
{
  void *probe;
  if (fstat (fd, &dlmmap_fork_file) != 0 || allocate_space (fd, 0, malloc_getpagesize))
    return -1;
  probe = mmap (NULL, malloc_getpagesize,""")
    replace(closures, "&& dlmmap_fork_copy_segments (dlmmap_fork_fd) != 0)",
            "&& dlmmap_fork_probe (dlmmap_fork_fd) != 0)")
    replace(closures, "  /* The copy has the same contents,", """  if (!dlmmap_fork_has_file ())
    dlmmap_fork_fd = -1;
  else if (dlmmap_fork_copy_segments (dlmmap_fork_fd) != 0)
    {
      close (dlmmap_fork_fd);
      dlmmap_fork_fd = -1;
    }

  /* The copy has the same contents,""")
    for expression in ("mmap (s->base + s->exec_offset, s->size, PROT_READ | PROT_EXEC,",
                       "mmap (s->base, s->size, PROT_READ | PROT_WRITE,",
                       "mmap (NULL, length, (prot & ~PROT_WRITE) | PROT_EXEC,",
                       "mmap (start, length, prot, flags, execfd, offset);"):
        replace(closures, expression, expression.replace("mmap (", "dlmmap_view ("))
    # dlmunmap retains dual mappings. Keep their private records for the same lifetime.
    content = closures.read_text(encoding="utf-8")
    start = content.index("static void\ndlmmap_fork_reset (void)")
    end = content.index("  open_temp_exec_file_opts_idx = 0;", start)
    replace(closures, content[start:end], """/* Reserve the record before publishing a mapping. At fork time allocation
   failure cannot be returned to the caller, and the parent's segment list
   is not safe to walk in the child. dlmunmap keeps these mappings alive.  */
static int
dlmmap_fork_reserve (void)
{
  size_t size;
  void *map;

  if (dlmmap_fork_nsegments < dlmmap_fork_map_size / sizeof (*dlmmap_fork_segments))
    return 0;

  size = dlmmap_fork_map_size ? 2 * dlmmap_fork_map_size : malloc_getpagesize;
  map = mmap (NULL, size, PROT_READ | PROT_WRITE,
              MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (map == MAP_FAILED)
    return -1;
  if (dlmmap_fork_segments != NULL)
    {
      memcpy (map, dlmmap_fork_segments,
              dlmmap_fork_nsegments * sizeof (*dlmmap_fork_segments));
      munmap (dlmmap_fork_segments, dlmmap_fork_map_size);
    }
  dlmmap_fork_segments = map;
  dlmmap_fork_map_size = size;
  return 0;
}

static void
dlmmap_fork_prepare (void)
{
  (void) PREACTION (gm);
  pthread_mutex_lock (&open_temp_exec_file_mutex);

  if (dlmmap_fork_nsegments == 0)
    return;

""")
    content = closures.read_text(encoding="utf-8")
    if content.count("  dlmmap_fork_reset ();") != 2:
        raise ValueError("Review the regenerated fork handlers before updating Source/")
    closures.write_text(content.replace("  dlmmap_fork_reset ();", "  dlmmap_fork_fd = -1;"),
                        encoding="utf-8")
    replace(closures, """  pthread_mutex_unlock (&open_temp_exec_file_mutex);
  POSTACTION (gm);
}

/* Map in a chunk""", """  /* Darwin assigns the child a new thread ID. It cannot unlock the
     recursive mutexes held by the parent, even on the forking thread.  */
  open_temp_exec_file_mutex = (pthread_mutex_t) PTHREAD_RECURSIVE_MUTEX_INITIALIZER;
  gm->mutex = (pthread_mutex_t) PTHREAD_RECURSIVE_MUTEX_INITIALIZER;
}

/* Map in a chunk""")
    replace(closures, "  if (allocate_space (execfd, offset, length))",
            "  if (dlmmap_fork_reserve () != 0 || allocate_space (execfd, offset, length))")
    replace(closures, "  execsize += length;", """  dlmmap_fork_segments[dlmmap_fork_nsegments++] =
    (struct dlmmap_fork_segment) { start, length, (char *)ptr - (char *)start };
  execsize += length;""")
    replace(closures,
            "if (execfd != -1)\n    close (execfd);\n  execfd = dlmmap_fork_fd;",
            "if (execfd != -1 && execfd_is_ours ())\n    close (execfd);\n  execfd = dlmmap_fork_fd;")

    # The code entries are 16 bytes apart. Each C field is a four-byte pointer.
    replace(output_dir / "include/ffitarget_arm64_32.h",
            "#define FFI_TRAMPOLINE_CLOSURE_OFFSET 16", "#define FFI_TRAMPOLINE_CLOSURE_OFFSET 8")
    replace(output_dir / "src/aarch64/sysv_arm64_32.S",
            "    ldp x17, x16, [x16]", "    ldp PTR_REG(17), PTR_REG(16), [x16]")
    source = output_dir / "src/aarch64/ffi_arm64_32.c"
    replace(source, "UINT64 avalue_tmp;", "uintptr_t avalue_tmp;")
    replace(source, "sizeof (UINT64));\n             avalue[i] = (void *)(UINT32)avalue_tmp;",
            "sizeof (avalue_tmp));\n             avalue[i] = (void *)avalue_tmp;")


def prepare_source_tree(libffi_dir: Path, output_dir: Path):
    if output_dir.exists():
        shutil.rmtree(output_dir)

    include_dir = output_dir / "include"
    src_common_dir = output_dir / "src" / "common"
    src_aarch64_dir = output_dir / "src" / "aarch64"
    src_x86_dir = output_dir / "src" / "x86"

    include_dir.mkdir(parents=True, exist_ok=True)
    src_common_dir.mkdir(parents=True, exist_ok=True)
    src_aarch64_dir.mkdir(parents=True, exist_ok=True)
    src_x86_dir.mkdir(parents=True, exist_ok=True)

    # Common sources used across all Apple targets.
    for src_file in sorted((libffi_dir / "src").glob("*.c")):
        shutil.copy2(src_file, src_common_dir / src_file.name)
    patch_trampoline_declaration(src_common_dir / "closures.c")

    arm64 = ARCH_BY_NAME["arm64"]
    arm64_32 = ARCH_BY_NAME["arm64_32"]
    x86_64 = ARCH_BY_NAME["x86_64"]

    # aarch64 source files for arm64 + arm64_32.
    aarch64_src = libffi_dir / "src" / "aarch64"
    copy_wrapped_file(
        aarch64_src / "ffi.c",
        src_aarch64_dir / "ffi_arm64.c",
        arm64["wrap_prefix"],
        arm64["wrap_suffix"],
    )
    copy_wrapped_file(
        aarch64_src / "sysv.S",
        src_aarch64_dir / "sysv_arm64.S",
        arm64["wrap_prefix"],
        arm64["wrap_suffix"],
    )
    patch_arm64_trampoline_branch(src_aarch64_dir / "sysv_arm64.S")
    copy_wrapped_file(
        aarch64_src / "ffi.c",
        src_aarch64_dir / "ffi_arm64_32.c",
        arm64_32["wrap_prefix"],
        arm64_32["wrap_suffix"],
    )
    copy_wrapped_file(
        aarch64_src / "sysv.S",
        src_aarch64_dir / "sysv_arm64_32.S",
        arm64_32["wrap_prefix"],
        arm64_32["wrap_suffix"],
    )
    shutil.copy2(aarch64_src / "internal.h", src_aarch64_dir / "internal_arm64.h")
    # Keep upstream include name so copied sources compile without patching includes.
    shutil.copy2(aarch64_src / "internal.h", src_aarch64_dir / "internal.h")

    # x86_64 source files.
    x86_src = libffi_dir / "src" / "x86"
    copy_wrapped_file(
        x86_src / "ffi64.c",
        src_x86_dir / "ffi64_x86_64.c",
        x86_64["wrap_prefix"],
        x86_64["wrap_suffix"],
    )
    copy_wrapped_file(
        x86_src / "ffiw64.c",
        src_x86_dir / "ffiw64_x86_64.c",
        x86_64["wrap_prefix"],
        x86_64["wrap_suffix"],
    )
    copy_wrapped_file(
        x86_src / "unix64.S",
        src_x86_dir / "unix64_x86_64.S",
        x86_64["wrap_prefix"],
        x86_64["wrap_suffix"],
    )
    copy_wrapped_file(
        x86_src / "win64.S",
        src_x86_dir / "win64_x86_64.S",
        x86_64["wrap_prefix"],
        x86_64["wrap_suffix"],
    )
    shutil.copy2(x86_src / "internal64.h", src_x86_dir / "internal64.h")
    shutil.copy2(x86_src / "asmnames.h", src_x86_dir / "asmnames.h")

    # Common public headers.
    for header in ["ffi_cfi.h", "ffi_common.h", "tramp.h"]:
        shutil.copy2(libffi_dir / "include" / header, include_dir / header)

    patch_include(include_dir / "ffi_common.h", "fficonfig.h")


def patch_config_sub(libffi_dir: Path):
    """Patch config.sub to recognize arm64_32 and Apple platform OS names."""
    config_sub = libffi_dir / "config.sub"
    content = config_sub.read_text(encoding="utf-8")
    patched = False
    # Add arm64_32 CPU recognition
    if "arm64_32" not in content:
        content = content.replace(
            "arm64-* | aarch64le-*)\n\t\tcpu=aarch64\n\t\t;;",
            "arm64-* | arm64_32-* | aarch64le-*)\n\t\tcpu=aarch64\n\t\t;;",
        )
        patched = True
    # Add watchos/tvos/visionos OS recognition
    if "watchos" not in content:
        content = content.replace(
            "| os9* | macos* | osx* | ios* \\",
            "| os9* | macos* | osx* | ios* | watchos* | tvos* | visionos* \\",
        )
        patched = True
    if patched:
        config_sub.write_text(content, encoding="utf-8")


def configure_and_generate_headers(libffi_dir: Path, output_dir: Path):
    host_machine = os.uname().machine
    include_output = output_dir / "include"

    patch_config_sub(libffi_dir)

    for arch in ARCH_CONFIGS:
        build_dir = libffi_dir / f"build_zd_{arch['name']}"
        if build_dir.exists():
            shutil.rmtree(build_dir)
        build_dir.mkdir(parents=True, exist_ok=True)

        env = os.environ.copy()
        env["CC"] = f"xcrun -sdk {arch['sdk']} clang -target {arch['target']}"
        env["LD"] = f"xcrun -sdk {arch['sdk']} ld -target {arch['target']}"
        env["CFLAGS"] = arch["version_min"]

        configure_host = arch.get("configure_host", arch["target"])
        configure_cmd = [
            "../configure",
            f"--host={configure_host}",
            f"--build={host_machine}-apple-darwin",
        ]
        run(configure_cmd, cwd=build_dir, env=env)

        suffix = arch["suffix"]
        copy_wrapped_file(
            build_dir / "include" / "ffi.h",
            include_output / f"ffi_{suffix}.h",
            arch["wrap_prefix"],
            arch["wrap_suffix"],
        )
        patch_include(include_output / f"ffi_{suffix}.h", "ffitarget.h")
        copy_wrapped_file(
            build_dir / "fficonfig.h",
            include_output / f"fficonfig_{suffix}.h",
            arch["wrap_prefix"],
            arch["wrap_suffix"],
        )
        if arch["name"] == "arm64":
            patch_arm64_pointer_authentication(include_output / f"fficonfig_{suffix}.h")
        copy_wrapped_file(
            build_dir / "include" / "ffitarget.h",
            include_output / f"ffitarget_{suffix}.h",
            arch["wrap_prefix"],
            arch["wrap_suffix"],
        )

    write_selector_header(include_output, "ffi", ARCH_CONFIGS)
    write_selector_header(include_output, "fficonfig", ARCH_CONFIGS)
    write_selector_header(include_output, "ffitarget", ARCH_CONFIGS)


def main():
    parser = argparse.ArgumentParser(
        description="Prepare Source/ tree for ZDLibffi from a libffi release tarball source"
    )
    parser.add_argument("--libffi-dir", required=True, help="Path to extracted libffi source directory")
    parser.add_argument("--output", required=True, help="Output Source directory path")
    args = parser.parse_args()

    libffi_dir = Path(args.libffi_dir).resolve()
    output_dir = Path(args.output).resolve()

    if not libffi_dir.exists():
        raise FileNotFoundError(f"libffi directory not found: {libffi_dir}")

    prepare_source_tree(libffi_dir, output_dir)
    configure_and_generate_headers(libffi_dir, output_dir)
    patch_apple_abi(output_dir)


if __name__ == "__main__":
    main()
