#!/usr/bin/env python3
import argparse
import io
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tarfile
import tempfile

NAMES = {
    "fex": ("FEXCore", "", ("libarm64ecfex.dll", "libwow64fex.dll")),
    "dxvk": ("DXVK", "DXVK-", ("d3d10core.dll", "d3d11.dll", "d3d8.dll", "d3d9.dll", "dxgi.dll")),
    "vkd3d": ("VKD3D", "VKD3D-Proton-", ("d3d12.dll", "d3d12core.dll")),
}
VERSION_PATTERNS = {
    "fex": r"FEX-[0-9]+(?:[.][0-9]+)*-(?:0|[1-9][0-9]*)",
    "dxvk": r"v[0-9]+(?:[.][0-9]+)+-(?:0|[1-9][0-9]*)",
    "vkd3d": r"[0-9]+(?:[.][0-9]+)+-(?:0|[1-9][0-9]*)",
}
CREDIT = {
    "fex": "Upstream FEX",
    "dxvk": "Upstream DXVK",
    "vkd3d": "Upstream VKD3D-Proton",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def pe_type(dll):
    h = dll.read_bytes()
    u16 = lambda i: struct.unpack_from("<H", h, i)[0]
    u32 = lambda i: struct.unpack_from("<I", h, i)[0]
    u64 = lambda i: struct.unpack_from("<Q", h, i)[0]
    p = u32(60)
    opt = p + 24
    require(h[:2] == b"MZ" and h[p:p+4] == b"PE\0\0" and u16(p+22) & 0x2000, f"not a PE DLL: {dll}")
    machine, magic = u16(p+4), u16(opt)
    if (machine, magic) == (0x14c, 0x10b):
        return "i386"
    if (machine, magic) == (0xaa64, 0x20b):
        return "arm64"
    require((machine, magic) == (0x8664, 0x20b), f"unexpected PE machine: {dll}")
    table = opt + u16(p+20)
    def from_rva(rva, count):
        for i in range(u16(p+6)):
            _, va, size, offset = struct.unpack_from("<4I", h, table+40*i+8)
            if va <= rva and rva+count <= va+size and offset+(rva-va)+count <= len(h):
                return offset + (rva-va)
        raise ValueError(f"unmapped RVA in PE metadata: {dll}")

    require(u16(p+20) >= 200 and u32(opt+108) > 10, f"missing PE load config: {dll}")
    rva, size = struct.unpack_from("<II", h, opt+112+10*8)
    require(rva and size >= 208, f"missing CHPE metadata: {dll}")
    lc = from_rva(rva, 208)
    require(u32(lc) >= 208, f"short load config: {dll}")
    image_base, chpe = u64(opt+24), u64(lc+200)
    require(chpe > image_base and u32(from_rva(chpe-image_base, 4)) != 0, f"missing ARM64EC metadata: {dll}")
    return "arm64ec"


def files_in(root):
    require(root.is_dir() and not root.is_symlink(), f"not a directory: {root}")
    result = {}
    for p in sorted(root.rglob("*")):
        require(not p.is_symlink(), f"unexpected symlink: {p}")
        if p.is_dir():
            continue
        require(p.is_file(), f"not a regular file: {p}")
        rel = p.relative_to(root).as_posix()
        require("\\" not in rel and all(ord(c) >= 32 for c in rel), f"invalid archive path: {rel!r}")
        result[rel] = p
    return result


def pack(a):
    typ, prefix, names = NAMES[a.component]
    code = a.version_code
    if a.component != "fex" and code is None:
        code = 0 if a.component == "dxvk" else 1
    require(code is not None and 0 <= code <= 2**31-1, "supply a nonnegative 32-bit --version-code (required for FEX)")
    require(len(a.version_name) <= 150 and re.fullmatch(VERSION_PATTERNS[a.component], a.version_name),
            "expected release tag and nonnegative commit count as version name")
    dirs = ["system32"] if a.component == "fex" else ["system32", "syswow64"]
    dlls = files_in(a.stage)
    wanted = {f"{d}/{n}" for d in dirs for n in names}
    require(set(dlls) == wanted, f"DLL set mismatch: missing={sorted(wanted-set(dlls))}; unexpected={sorted(set(dlls)-wanted)}")
    for rel, dll in dlls.items():
        expected = "i386" if rel.startswith("syswow64/") else "arm64" if dll.name == "libwow64fex.dll" else "arm64ec"
        require(pe_type(dll) == expected, f"{rel} is not {expected}")
    members = dlls
    profile = {"type": typ, "versionName": a.version_name, "versionCode": code,
               "description": CREDIT[a.component] + ". https://github.com/Huggo2/wcp-autobuild"}
    if a.component == "fex":
        profile["author"] = "FEX-Emu"
    profile["files"] = [{"source": f"{d}/{n}", "target": "${"+d+"}/"+n} for d in dirs for n in names]
    metadata = (json.dumps(profile, indent=2) + "\n").encode()
    a.out.mkdir(parents=True, exist_ok=True)
    target = a.out / (prefix + a.version_name + ".wcp")
    command = ["xz", "-6", "-c"] if a.component == "fex" else ["zstd", "-q", "-3", "-c"]
    with tempfile.NamedTemporaryFile(dir=a.out, delete=False) as out:
        tmp = Path(out.name)
    try:
        with tmp.open("wb") as stream, subprocess.Popen(command, stdin=subprocess.PIPE, stdout=stream) as proc:
            with proc.stdin, tarfile.open(fileobj=proc.stdin, mode="w|") as archive:
                def add(name, size, mode, f=None):
                    entry = tarfile.TarInfo(name)
                    entry.mode, entry.size = mode, size
                    if f is None:
                        entry.type = tarfile.DIRTYPE
                    archive.addfile(entry, f)
                parents = {parent for n in members for parent in Path(n).parents if parent != Path(".")}
                for parent in sorted(parents, key=lambda p: (len(p.parts), p)):
                    add(str(parent), 0, 0o755)
                add("profile.json", len(metadata), 0o644, io.BytesIO(metadata))
                for n,p in sorted(members.items()):
                    with p.open("rb") as f:
                        add(n, p.stat().st_size, 0o755 if n in dlls else 0o644, f)
            require(proc.wait() == 0, "archive compression failed")
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    print(target.resolve())


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Build a Winlator component from staged DLLs.")
    cli.add_argument("component", choices=NAMES)
    cli.add_argument("--stage", type=Path, required=True, help="directory containing only system32[/syswow64] DLLs")
    cli.add_argument("--version-name", required=True, help="Winlator profile versionName (not the asset filename)")
    cli.add_argument("--version-code", type=int, help="FEX: workflow run number; DXVK/VKD3D defaults: 0/1")
    cli.add_argument("--out", type=Path, required=True, help="output directory; prints path of finished WCP")
    try:
        pack(cli.parse_args())
    except (OSError, ValueError, struct.error) as exc:
        sys.exit(f"package-wcp: {exc}")
