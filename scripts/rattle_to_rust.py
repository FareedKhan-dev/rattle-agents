"""Turn a Rattle service into Rust, so that the same code can be built by rustc instead of Rattle.

    python3 rattle_to_rust.py SRC.rt OUT.rs [--crate NAME=LIB.rt ...]

What changes, and nothing else:
- the marks Rust has no use for go (`#[total]`, `#[partial]`, `#[unconfined]`, `#[never_panics]`,
  `#![targets(...)]`, `#![total]`, `#[derive(Drop)]`, and stated drops with no body: Rust's types already drop);
- ghost fields (`ghost NAME: { ... },`, a type invariant for the prover) go: they hold no data;
- contract clauses between a signature and its body go (`requires`, `ensures`, `spec`, `always`, which may span
  lines; braces are balanced to find their end);
- `use std::io::{self, Errno};` is replaced by a small `io` module with the same `read` and `write` on raw
  descriptors (no buffering, so the system calls match the Rattle program's);
- `use std::os::linux;` is replaced by a `linux` module whose functions make the same raw system calls, one
  `syscall` instruction each, and `std::env::args()` gets the `next_bytes` method Rattle's `Args` has;
- `fn main() -> u8` becomes `rattle_main`, which a Rust `main` calls for its exit status;
- each `--crate NAME=LIB.rt` is converted the same way and included as `mod NAME`.
Every line of the algorithm is kept as written, so the two builds differ only in their compilers. Rust checks
slice bounds at run time (aborting, with `panic=abort`) where Rattle proved them; arithmetic is unchecked at
opt-level 3, which changes nothing for code whose arithmetic is proved never to overflow.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

DROP_LINES = re.compile(r"^\s*(#\[total\]|#\[unconfined\]|#\[never_panics\]|#\[partial\]|#!\[targets\([^)]*\)\]|"
                        r"#!\[total\]|#!\[never_panics\]|#\[derive\(Drop\)\])\s*$")
CLAUSE = re.compile(r"^\s*(requires|ensures|spec|always|total_if|panics_only_if)\b")
# A ghost field states a type invariant for the prover; it holds no data, so Rust has no field for it
GHOST = re.compile(r"^\s*ghost\s+\w+\s*:")
SHIM = '''
/// Raw reads and writes on descriptors, as the Rattle program makes them.
#[allow(dead_code)]
mod io {
    use std::fs::File;
    use std::io::{Read, Write};
    use std::mem::ManuallyDrop;
    use std::os::fd::FromRawFd;

    pub type Errno = std::io::Error;

    pub fn read(fd: u32, buffer: &mut [u8]) -> Result<usize, Errno> {
        let mut file = ManuallyDrop::new(unsafe { File::from_raw_fd(fd as i32) });
        file.read(buffer)
    }

    pub fn write(fd: u32, bytes: &[u8]) -> Result<usize, Errno> {
        let mut file = ManuallyDrop::new(unsafe { File::from_raw_fd(fd as i32) });
        file.write(bytes)
    }
}
#[allow(unused_imports)]
use io::Errno;
'''

LINUX_SHIM = '''
/// Raw system calls, as Rattle's `std::os::linux` makes them: Linux's arguments in Linux's order, one `syscall`
/// each, and minus an error's number on failure.
#[allow(dead_code)]
mod linux {
    use std::arch::asm;

    unsafe fn call6(number: usize, a: usize, b: usize, c: usize, d: usize, e: usize, f: usize) -> isize {
        let result: isize;
        asm!("syscall", inlateout("rax") number as isize => result, in("rdi") a, in("rsi") b, in("rdx") c,
             in("r10") d, in("r8") e, in("r9") f, lateout("rcx") _, lateout("r11") _, options(nostack));
        result
    }

    pub fn read(fd: u32, buffer: &mut [u8]) -> isize {
        unsafe { call6(0, fd as usize, buffer.as_mut_ptr() as usize, buffer.len(), 0, 0, 0) }
    }

    pub fn write(fd: u32, bytes: &[u8]) -> isize {
        unsafe { call6(1, fd as usize, bytes.as_ptr() as usize, bytes.len(), 0, 0, 0) }
    }

    pub unsafe fn close(fd: u32) -> isize {
        call6(3, fd as usize, 0, 0, 0, 0, 0)
    }

    pub fn fsync(fd: u32) -> isize {
        unsafe { call6(74, fd as usize, 0, 0, 0, 0, 0) }
    }

    pub fn getdents64(fd: u32, buffer: &mut [u8], count: u32) -> isize {
        unsafe { call6(217, fd as usize, buffer.as_mut_ptr() as usize, count as usize, 0, 0, 0) }
    }

    pub fn mkdirat(directory: u32, path: &[u8], mode: u32) -> isize {
        unsafe { call6(258, directory as usize, path.as_ptr() as usize, mode as usize, 0, 0, 0) }
    }

    pub fn unlinkat(directory: u32, path: &[u8], flags: u32) -> isize {
        unsafe { call6(263, directory as usize, path.as_ptr() as usize, flags as usize, 0, 0, 0) }
    }

    pub fn renameat2(old_directory: u32, old: &[u8], new_directory: u32, new: &[u8], flags: u32) -> isize {
        unsafe {
            call6(316, old_directory as usize, old.as_ptr() as usize, new_directory as usize, new.as_ptr() as usize,
                  flags as usize, 0)
        }
    }

    pub fn statx(directory: u32, path: &[u8], flags: u32, mask: u32, record: &mut [u8]) -> isize {
        unsafe {
            call6(332, directory as usize, path.as_ptr() as usize, flags as usize, mask as usize,
                  record.as_mut_ptr() as usize, 0)
        }
    }

    pub fn openat2(directory: u32, path: &[u8], how: &[u8], size: usize) -> isize {
        unsafe { call6(437, directory as usize, path.as_ptr() as usize, how.as_ptr() as usize, size, 0, 0) }
    }
}
'''

ARGS_SHIM = '''
/// Rattle's `Args::next_bytes`: the next argument's bytes, kept for the whole run.
trait NextBytes {
    fn next_bytes(&mut self) -> Option<&'static [u8]>;
}

impl NextBytes for std::env::ArgsOs {
    fn next_bytes(&mut self) -> Option<&'static [u8]> {
        use std::os::unix::ffi::OsStringExt;
        match self.next() {
            Some(argument) => {
                let bytes: &'static [u8] = Box::leak(argument.into_vec().into_boxed_slice());
                Some(bytes)
            }
            None => None,
        }
    }
}
'''


def convert(text: str) -> str:
    out = []
    lines = text.split("\n")
    i = 0
    in_signature = False
    while i < len(lines):
        line = lines[i]
        if DROP_LINES.match(line) or GHOST.match(line):
            i += 1
            continue
        if line.strip() in ("use std::io::{self, Errno};", "use std::os::linux;"):
            i += 1
            continue
        stripped = line.strip()
        if re.match(r"^(pub\s+)?(asm\s+)?fn\s", stripped) and not stripped.endswith("{") and not stripped.endswith(";"):
            in_signature = True
            out.append(line)
            i += 1
            continue
        if in_signature and CLAUSE.match(line):
            depth = line.count("{") - line.count("}")
            i += 1
            while depth > 0 and i < len(lines):
                depth += lines[i].count("{") - lines[i].count("}")
                i += 1
            continue
        # The line that opens the body ends the signature (a signature may span several lines)
        if in_signature and stripped.endswith("{"):
            in_signature = False
        out.append(line)
        i += 1
    result = "\n".join(out)
    result = re.sub(r"\bfn main\(\) -> u8\b", "fn rattle_main() -> u8", result)
    # A stated drop with no body (`fn drop(&mut self) spec {...};`) is the default drop: Rust's types already drop,
    # so the whole `impl Drop` goes
    result = re.sub(r"\nimpl Drop for \w+ \{\s*fn drop\(&mut self\)\s*\}\n", "\n", result)
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("out")
    ap.add_argument("--crate", action="append", default=[])
    a = ap.parse_args()
    src = Path(a.src)
    source = src.read_text(encoding="utf-8")
    body = convert(source)
    head = (f"//! Made by scripts/rattle_to_rust.py from {src.as_posix()}: the same code, to be built by rustc.\n"
            f"//! Do not edit by hand; regenerate it after the Rattle source changes.\n")
    parts = [head, body, SHIM]
    if "use std::os::linux;" in source:
        parts.append(LINUX_SHIM)
    if "std::env::args()" in source:
        parts[1] = parts[1].replace("std::env::args()", "std::env::args_os()")
        parts.append(ARGS_SHIM)
    for spec in a.crate:
        name, path = spec.split("=", 1)
        crate = convert(Path(path).read_text(encoding="utf-8"))
        crate = "\n".join(x for x in crate.split("\n") if not x.startswith("//!"))
        parts.append(f"\n#[allow(dead_code)]\nmod {name} {{\n{crate}\n}}\n")
    parts.append("\nfn main() -> std::process::ExitCode {\n    std::process::ExitCode::from(rattle_main())\n}\n")
    Path(a.out).write_text("".join(parts), encoding="utf-8", newline="\n")
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
