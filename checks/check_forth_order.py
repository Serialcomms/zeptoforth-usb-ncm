#!/usr/bin/env python3
"""Check single-pass definition order in the refactored USB Forth files.

Forth compiles in one pass, so a word must be defined before it is used.
Splitting a 1500-line file by hand is exactly where that gets broken, so
this walks the include order and flags any use of a word from these files
that comes before its definition.
"""

import re
import sys

FILES = [
    "src/rp_common/forth/usb_constants.fs",
    "src/rp_common/forth/usb_cdc_buffers.fs",
    "src/rp_common/forth/usb_core.fs",
    "src/rp_common/forth/usb_class_cdc.fs",
    "src/rp_common/forth/usb_class_msc.fs",
    "src/rp_common/forth/usb_class_ncm.fs",
    "DEVICE",   # placeholder: one of the alternative device definitions
    "src/rp_common/forth/usb.fs",
    # then, loaded at runtime on top of that image, in loader order
    "extra/rp_common/net/buffer_queue.fs",
    "extra/rp_common/net/frame_interface.fs",
    "extra/rp_common/usb_ncm/usb_ncm_frame.fs",
    "extra/rp_common/net/net_consts.fs",
    "extra/rp_common/net/net_config.fs",
    "extra/rp_common/net/net_misc.fs",
    "extra/rp_common/net/frame_process.fs",
    "extra/rp_common/net/net.fs",
    "extra/rp_common/net/net_ipv4.fs",
    "extra/rp_common/net/net_diagnostic.fs",
    "extra/rp_common/net/endpoint_process.fs",
    "extra/rp_common/net/simple_net_ipv4.fs",
    "extra/rp_common/simple_usb_ncm_net_ipv4.fs",
    "extra/rp_common/net_tools/usb_ncm_ipv4_base.fs",
    "extra/rp_common/net_tools/http_server.fs",
    "extra/rp_common/net_tools/http_server_time.fs",
    "extra/rp_common/net_tools/usb_ncm_http_ipv4.fs",
    # the file-server chain, loaded instead of usb_ncm_http_ipv4.fs
    "extra/rp_common/net_tools/http_server_files.fs",
    "extra/rp_common/net_tools/usb_ncm_files_ipv4.fs",
    "extra/rp_common/diagnostics/usb_ncm_files_timing.fs",
    # the diagnostics display words, loaded last
    "extra/rp_common/diagnostics/lock_diag.fs",
    "extra/rp_common/diagnostics/frame_process_diag.fs",
    "extra/rp_common/diagnostics/ipv4_endpoints.fs",
    "extra/rp_common/diagnostics/http_diag.fs",
    "extra/rp_common/diagnostics/usb_ncm_endpoint_probe.fs",
]

# Definition forms, as ( regex, group holding the defined name )
DEFINERS = [
    re.compile(r"^\s*:\s+(\S+)"),
    re.compile(r"^\s*variable\s+(\S+)"),
    re.compile(r"^\s*create\s+(\S+)"),
    re.compile(r"^\s*begin-structure\s+(\S+)"),
    # these follow a value on the line, so anchor them as whole tokens
    re.compile(r"(?:^|\s)constant\s+(\S+)"),
    re.compile(r"(?:^|\s)value\s+(\S+)"),
    re.compile(r"(?:^|\s)buffer:\s+(\S+)"),
    re.compile(r"(?:^|\s)aligned-buffer:\s+(\S+)"),
    re.compile(r"(?:^|\s)c?h?field:\s+(\S+)"),
    re.compile(r"(?:^|\s)\+field\s+(\S+)"),
    # class members and methods: scoped to their class, but they do put the
    # name in scope at that point, so count them as definitions
    re.compile(r"(?:^|\s)member\s+(\S+)"),
    re.compile(r"^\s*method\s+(\S+)"),
]


def strip_comments(line):
    """Remove \\ line comments and ( ... ) inline comments."""
    line = re.sub(r"(^|\s)\\\s.*$", " ", line)
    line = re.sub(r"(^|\s)\\$", " ", line)
    line = re.sub(r"\(\s[^)]*\)", " ", line)
    return line


def strip_strings(line):
    """Remove the bodies of c" ...", s" ..." and ." ..." literals, whose
    text can otherwise look like Forth (a message mentioning "constant"
    reads as a definition)."""
    return re.sub(r'(?:^|\s)[.cs]"\s[^"]*"', " ", line)


def tokens(line):
    return [t for t in strip_strings(strip_comments(line)).split() if t]


def definitions(path):
    """Map word -> first line number where it is defined."""
    defs = {}
    for lineno, raw in enumerate(open(path), 1):
        line = strip_strings(strip_comments(raw))
        for pattern in DEFINERS:
            for name in pattern.findall(line):
                defs.setdefault(name, lineno)
    return defs


DEVICE_VARIANTS = [
    "src/rp_common/forth/usb_device.fs",

]


def main(files):
    all_defs = {}          # word -> (file index, line)
    problems = []
    FILES = files

    for index, path in enumerate(FILES):
        for word, lineno in definitions(path).items():
            all_defs.setdefault(word, (index, lineno))

    for index, path in enumerate(FILES):
        local = definitions(path)
        for lineno, raw in enumerate(open(path), 1):
            line = strip_comments(raw)
            # skip the definition site itself
            is_def_line = any(p.search(line) for p in DEFINERS)
            for token in tokens(raw):
                word = token.lstrip("'[]").rstrip("]")
                if word not in all_defs:
                    continue
                def_index, def_line = all_defs[word]
                if def_index > index:
                    problems.append(
                        f"{path}:{lineno}: uses {word!r}, "
                        f"defined later in {FILES[def_index]}:{def_line}")
                elif def_index == index and def_line > lineno:
                    if is_def_line and word in local:
                        continue
                    problems.append(
                        f"{path}:{lineno}: uses {word!r}, "
                        f"defined below at line {def_line}")

    if problems:
        print(f"{len(problems)} ordering problem(s):")
        for p in problems:
            print("  " + p)
        return 1

    print(f"PASS: no forward references across {len(FILES)} files "
          f"({len(all_defs)} words tracked)")
    return 0


status = 0
for device in DEVICE_VARIANTS:
    print(f"load order with {device.split('/')[-1]}:")
    status |= main([device if f == "DEVICE" else f for f in FILES])
sys.exit(status)
