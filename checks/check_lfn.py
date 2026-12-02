#!/usr/bin/env python3
"""Model of the FAT long file name assembly added to fat32.fs.

Mirrors lfn-char-offset, lfn-entry-chars, lfn-checksum, reset-long-name,
accumulate-long-name and end-long-name, and checks them against chains
built the way a host builds them. This is a model, not a test of the Forth:
it verifies the algorithm, and drifts if the Forth changes without it.

Run from the top of the tree: python3 -I checks/check_lfn.py
"""

import random
import sys

LFN_CHARS_PER_ENTRY = 13
MAX_LFN_ENTRIES = 20
MAX_LONG_NAME_LEN = 255
LONG_NAME_BUFFER_SIZE = MAX_LFN_ENTRIES * LFN_CHARS_PER_ENTRY

failures = []


def check(cond, what):
    if not cond:
        failures.append(what)


# --- mirrors of the Forth words ---------------------------------------------

def lfn_char_offset(index):
    if index < 5:
        return 1 + index * 2
    if index < 11:
        return 14 + (index - 5) * 2
    return 28 + (index - 11) * 2


def lfn_entry_chars(dest, at, entry):
    """Copy up to 13 characters, stopping at a terminator. Returns the count."""
    for i in range(LFN_CHARS_PER_ENTRY):
        src = lfn_char_offset(i)
        char = entry[src] | (entry[src + 1] << 8)
        if char == 0 or char == 0xFFFF:
            return i
        dest[at + i] = char & 0xFF
    return LFN_CHARS_PER_ENTRY


def lfn_entry_checksum(entry):
    return entry[13]


def lfn_checksum(short_eleven):
    """Rotate right then add, as the Forth does with or rather than plus."""
    total = 0
    for byte in short_eleven:
        total = ((0x80 if total & 1 else 0) | (total >> 1)) + byte
        total &= 0xFF
    return total


def spec_checksum(short_eleven):
    """The form the FAT specification gives, for comparison."""
    total = 0
    for byte in short_eleven:
        total = (((0x80 if total & 1 else 0) + (total >> 1)) + byte) & 0xFF
    return total


class Dir:
    def __init__(self):
        self.buf = bytearray(LONG_NAME_BUFFER_SIZE)
        self.length = 0
        self.partial = 0
        self.next_seq = -1
        self.sum = 0

    def reset(self):
        self.next_seq = -1
        self.partial = 0
        self.sum = 0

    def accumulate(self, entry):
        seq = entry[0] & 0x1F
        if entry[0] == 0xE5:
            seq = -1
        end = bool(entry[0] & 0x40) and entry[0] != 0xE5
        if seq < 1 or seq > MAX_LFN_ENTRIES:
            self.reset()
            return
        if end:
            self.reset()
            self.sum = lfn_entry_checksum(entry)
            at = (seq - 1) * LFN_CHARS_PER_ENTRY
            self.partial = at + lfn_entry_chars(self.buf, at, entry)
            self.next_seq = seq - 1
        else:
            if seq == self.next_seq and lfn_entry_checksum(entry) == self.sum:
                at = (seq - 1) * LFN_CHARS_PER_ENTRY
                lfn_entry_chars(self.buf, at, entry)
                self.next_seq = seq - 1
            else:
                self.reset()

    def end(self, short_eleven):
        if self.next_seq == 0 and self.sum == lfn_checksum(short_eleven):
            self.length = self.partial
        else:
            self.length = 0
        self.reset()

    def long_name(self):
        return bytes(self.buf[: self.length]).decode("latin-1")


# --- building chains the way a host does ------------------------------------

def build_chain(name, short_eleven):
    """The entries a host writes: reverse order, end marker on the first."""
    chars = [ord(c) for c in name]
    pieces = [
        chars[i : i + LFN_CHARS_PER_ENTRY]
        for i in range(0, len(chars), LFN_CHARS_PER_ENTRY)
    ]
    checksum = lfn_checksum(short_eleven)
    entries = []
    for seq in range(len(pieces), 0, -1):
        piece = pieces[seq - 1]
        entry = bytearray(32)
        entry[0] = seq | (0x40 if seq == len(pieces) else 0)
        entry[11] = 0x0F
        entry[13] = checksum
        for i in range(LFN_CHARS_PER_ENTRY):
            value = piece[i] if i < len(piece) else (0x0000 if i == len(piece) else 0xFFFF)
            off = lfn_char_offset(i)
            entry[off] = value & 0xFF
            entry[off + 1] = (value >> 8) & 0xFF
        entries.append(bytes(entry))
    return entries


def short_name_for(base, ext):
    return (base.ljust(8)[:8] + ext.ljust(3)[:3]).encode("ascii")


def round_trip(name, short_eleven=None):
    short_eleven = short_eleven or short_name_for("INDEX~1", "HTM")
    d = Dir()
    for entry in build_chain(name, short_eleven):
        d.accumulate(entry)
    d.end(short_eleven)
    return d.long_name()


# --- checks -----------------------------------------------------------------

# the two checksum forms agree
random.seed(20261202)
for _ in range(2000):
    name = bytes(random.randrange(256) for _ in range(11))
    check(lfn_checksum(name) == spec_checksum(name), f"checksum disagrees for {name!r}")

# the character offsets cover 1..10, 14..25 and 28..31 exactly once
offsets = sorted(lfn_char_offset(i) for i in range(LFN_CHARS_PER_ENTRY))
expected = sorted(list(range(1, 11, 2)) + list(range(14, 26, 2)) + [28, 30])
check(offsets == expected, f"character offsets wrong: {offsets}")

# real names from the documentation tree round-trip
for name in (
    "index.html",
    "genindex.html",
    "searchindex.js",
    "complex_float32.html",
    "documentation_options.js",
    "sphinx_highlight.js",
    "basic.css",
    "a",
):
    check(round_trip(name) == name, f"round trip failed for {name!r}")

# lengths either side of the thirteen-character boundaries
for length in list(range(1, 40)) + [MAX_LONG_NAME_LEN - 1, MAX_LONG_NAME_LEN]:
    name = "".join(chr(ord("a") + (i % 26)) for i in range(length))
    got = round_trip(name)
    check(got == name, f"round trip failed at length {length}: {got!r}")

# a 255-character name needs twenty entries and must still fit
longest = "x" * MAX_LONG_NAME_LEN
check(len(build_chain(longest, short_name_for("X~1", "TXT"))) == MAX_LFN_ENTRIES,
      "a 255-character name should need exactly twenty entries")
check(round_trip(longest, short_name_for("X~1", "TXT")) == longest,
      "the longest permitted name should round-trip")

# a chain whose checksum does not match its short entry is discarded
short = short_name_for("INDEX~1", "HTM")
d = Dir()
for entry in build_chain("index.html", short):
    d.accumulate(entry)
d.end(short_name_for("OTHER~1", "HTM"))
check(d.length == 0, "a chain with a mismatched checksum should be discarded")

# a chain missing its first entry is discarded
d = Dir()
for entry in build_chain("complex_float32.html", short)[1:]:
    d.accumulate(entry)
d.end(short)
check(d.length == 0, "a chain with no end marker should be discarded")

# a chain missing its last entry is discarded
d = Dir()
for entry in build_chain("complex_float32.html", short)[:-1]:
    d.accumulate(entry)
d.end(short)
check(d.length == 0, "an incomplete chain should be discarded")

# an interleaved chain from another file is discarded
d = Dir()
other = short_name_for("OTHER~1", "HTM")
mixed = build_chain("complex_float32.html", short)
mixed.insert(1, build_chain("something_else.html", other)[0])
for entry in mixed:
    d.accumulate(entry)
d.end(short)
check(d.length == 0, "an interleaved chain should be discarded")

# an entry with no chain at all reports no long name
d = Dir()
d.end(short)
check(d.length == 0, "an entry with no preceding chain should have no long name")

# a short entry following a complete chain, then another with none, does not
# inherit the first one's name
d = Dir()
for entry in build_chain("index.html", short):
    d.accumulate(entry)
d.end(short)
check(d.long_name() == "index.html", "the first entry should get its name")
d.end(short_name_for("README", "TXT"))
check(d.length == 0, "the next entry should not inherit it")

if failures:
    print(f"FAIL  {len(failures)} of the long name checks did not hold")
    for line in failures[:12]:
        print(f"  {line}")
    sys.exit(1)

print("PASS  long name assembly: checksum, offsets, round trips, chain rejection")
