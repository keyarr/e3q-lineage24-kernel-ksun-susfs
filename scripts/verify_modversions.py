#!/usr/bin/env python3
"""Offline verification of vermagic and CONFIG_MODVERSIONS CRCs for all device .ko modules."""

import glob
import os
import struct
import sys
from pathlib import Path

WORKDIR = Path("/home/erick/Documentos/projetos/oems24/kernel-ksun-susfs")
EXPECTED_VERMAGIC = "6.1.177-gfa5eaa9fa454 SMP preempt mod_unload modversions aarch64"


def parse_elf_sections(data: bytes):
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise ValueError("Not a 64-bit little-endian ELF")
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, sh_link, sh_info, sh_addralign, sh_entsize = struct.unpack_from(
            "<IIQQQQIIQQ", data, off
        )
        sections.append((sh_name, sh_type, sh_offset, sh_size, sh_link, sh_entsize))
    shstr_off, shstr_sz = sections[e_shstrndx][2], sections[e_shstrndx][3]
    shstr = data[shstr_off : shstr_off + shstr_sz]

    def get_name(idx: int) -> str:
        end = shstr.find(b"\x00", idx)
        return shstr[idx:end].decode("utf-8", errors="replace")

    out = {}
    for sh_name, sh_type, sh_offset, sh_size, sh_link, sh_entsize in sections:
        out[get_name(sh_name)] = (sh_type, sh_offset, sh_size, sh_link, sh_entsize)
    return out


def get_modinfo_vermagic(data: bytes, sections: dict) -> str | None:
    if ".modinfo" not in sections:
        return None
    _, off, sz, _, _ = sections[".modinfo"]
    blob = data[off : off + sz]
    for entry in blob.split(b"\x00"):
        if entry.startswith(b"vermagic="):
            return entry[len(b"vermagic=") :].decode("utf-8", errors="replace")
    return None


def get_versions(data: bytes, sections: dict) -> list[tuple[str, int]]:
    if "__versions" not in sections:
        return []
    _, off, sz, _, _ = sections["__versions"]
    res = []
    for pos in range(0, sz, 64):
        if pos + 64 > sz:
            break
        crc, raw_name = struct.unpack_from("<Q56s", data, off + pos)
        name = raw_name.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        if name:
            res.append((name, crc))
    return res


def get_exported_symbols(data: bytes, sections: dict) -> set[str]:
    exported = set()
    if ".symtab" not in sections:
        return exported
    _, sym_off, sym_sz, sym_link, sym_entsize = sections[".symtab"]
    # Find strtab by section name ".strtab"
    if ".strtab" not in sections:
        return exported
    _, str_off, str_sz, _, _ = sections[".strtab"]
    strtab = data[str_off : str_off + str_sz]
    entsize = sym_entsize or 24
    for pos in range(0, sym_sz, entsize):
        st_name = struct.unpack_from("<I", data, sym_off + pos)[0]
        end = strtab.find(b"\x00", st_name)
        name = strtab[st_name:end].decode("utf-8", errors="replace")
        if name.startswith("__ksymtab_"):
            exported.add(name[len("__ksymtab_") :])
        elif name.startswith("__crc_"):
            exported.add(name[len("__crc_") :])
    return exported


def load_module_symvers(path: Path) -> tuple[dict[str, int], dict[str, int]]:
    vmlinux_crcs = {}
    all_crcs = {}
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3:
                continue
            crc = int(parts[0], 16)
            sym = parts[1]
            mod = parts[2]
            all_crcs[sym] = crc
            if mod == "vmlinux":
                vmlinux_crcs[sym] = crc
    return vmlinux_crcs, all_crcs


def main() -> int:
    symvers_path = WORKDIR / "out" / "Module.symvers"
    if not symvers_path.exists():
        print(f"ERROR: {symvers_path} not found", file=sys.stderr)
        return 1

    # Check in-tree built .ko vermagic
    intree_kos = sorted((WORKDIR / "out").rglob("*.ko"))
    if not intree_kos:
        print("ERROR: no in-tree .ko built in out/", file=sys.stderr)
        return 1
    sample_ko = intree_kos[0]
    sample_data = sample_ko.read_bytes()
    built_vermagic = get_modinfo_vermagic(sample_data, parse_elf_sections(sample_data))
    print(f"Built in-tree sample ({sample_ko.relative_to(WORKDIR)}): vermagic={built_vermagic!r}")
    if built_vermagic != EXPECTED_VERMAGIC:
        print(f"ERROR: built vermagic != expected {EXPECTED_VERMAGIC!r}", file=sys.stderr)
        return 1

    vmlinux_crcs, all_built_crcs = load_module_symvers(symvers_path)
    print(f"Loaded Module.symvers: {len(vmlinux_crcs)} vmlinux symbols, {len(all_built_crcs)} total symbols")

    ko_files = sorted(
        list((WORKDIR / "device_modules" / "vendor_dlkm").glob("*.ko"))
        + list((WORKDIR / "device_modules" / "vendor_boot").glob("*.ko"))
    )
    print(f"Scanning {len(ko_files)} device .ko modules...")

    device_exported = set()
    parsed = []
    vermagic_mismatches = []

    for ko in ko_files:
        data = ko.read_bytes()
        secs = parse_elf_sections(data)
        vm = get_modinfo_vermagic(data, secs)
        if vm != built_vermagic:
            vermagic_mismatches.append((str(ko.relative_to(WORKDIR)), vm))
        device_exported.update(get_exported_symbols(data, secs))
        parsed.append((ko, get_versions(data, secs)))

    crc_mismatches = []
    missing_syms = []
    checked_syms = 0
    spotlight = {"msm_drm.ko": 0, "camera.ko": 0, "qca_cld3_kiwi_v2.ko": 0, "rmnet_core.ko": 0}

    for ko, vers in parsed:
        rel = str(ko.relative_to(WORKDIR))
        for sym, crc in vers:
            checked_syms += 1
            if sym in vmlinux_crcs:
                if vmlinux_crcs[sym] != crc:
                    crc_mismatches.append((rel, sym, hex(crc), hex(vmlinux_crcs[sym])))
            elif sym in all_built_crcs:
                if all_built_crcs[sym] != crc:
                    crc_mismatches.append((rel, sym, hex(crc), hex(all_built_crcs[sym])))
            elif sym not in device_exported:
                missing_syms.append((rel, sym, hex(crc)))
        if ko.name in spotlight:
            spotlight[ko.name] = len(vers)

    print(f"Total modules verified: {len(ko_files)}")
    print(f"Total __versions entries checked: {checked_syms}")
    print(f"Spotlight modules (symbols verified): {spotlight}")
    print(f"Vermagic mismatches: {len(vermagic_mismatches)}")
    for item in vermagic_mismatches[:10]:
        print("  VERMAGIC MISMATCH:", item)
    print(f"CRC mismatches: {len(crc_mismatches)}")
    for item in crc_mismatches[:20]:
        print("  CRC MISMATCH:", item)
    print(f"Missing vmlinux/device symbols: {len(missing_syms)}")
    for item in missing_syms[:20]:
        print("  MISSING SYM:", item)

    if vermagic_mismatches or crc_mismatches or missing_syms:
        return 1
    print("HARD GATE PASSED: 0 vermagic mismatches, 0 CRC mismatches, 0 missing symbols.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
