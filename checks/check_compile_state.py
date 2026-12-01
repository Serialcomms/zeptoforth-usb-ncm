#!/usr/bin/env python3
"""Check conditional compilation inside colon definitions.

[if] is immediate: it takes its flag at the moment it is compiled. Outside
a definition an ordinary constant before it is executed, so the flag is
there. Inside a definition that constant is compiled instead, and [if]
finds an empty stack -- a stack underflow while the definition is being
uploaded, with nothing to say why.

The fix is to bracket the flag, as zeptoforth's own sources do:

    : u@ ( adr -- x )  [ rp2350? ] [if] ... [else] ... [then] ;

So: every [if] inside a colon definition must be preceded by ']'. This
walks the USB sources and checks that.
"""

import glob
import re
import sys

FILES = (sorted(glob.glob("src/rp_common/forth/usb*.fs"))
         + sorted(glob.glob("extra/rp_common/usb_ncm/*.fs"))
         + sorted(glob.glob("extra/rp_common/simple_usb_ncm*.fs"))
         + sorted(glob.glob("extra/rp_common/net_tools/usb_ncm*.fs")))


def strip_comments(line):
    line = re.sub(r"(^|\s)\\\s.*$", " ", line)
    line = re.sub(r"(^|\s)\\$", " ", line)
    line = re.sub(r"\(\s[^)]*\)", " ", line)
    return line


def strip_strings(line):
    return re.sub(r'(?:^|\s)[.cs]"\s[^"]*"', " ", line)


problems = []
checked = 0

for path in FILES:
    # Track colon-definition depth across lines: a definition starts at a
    # ':' token and ends at the matching ';'. :noname counts too.
    in_definition = False
    brackets = 0          # depth of [ ... ], inside which we interpret
    for lineno, raw in enumerate(open(path), 1):
        tokens = strip_strings(strip_comments(raw)).split()
        for index, token in enumerate(tokens):
            if token == "[":
                brackets += 1
            elif token == "]":
                brackets = max(0, brackets - 1)
            elif token in (":", ":noname"):
                in_definition = True
            elif token.startswith(";"):
                in_definition = False
            elif token == "[if]":
                checked += 1
                # inside [ ... ] the flag is executed, so a bare one is fine
                if not in_definition or brackets:
                    continue
                previous = tokens[index - 1] if index else ""
                if previous != "]":
                    problems.append(
                        f"{path}:{lineno}: [if] inside a definition takes its "
                        f"flag from {previous!r}, which is compiled rather "
                        f"than executed -- bracket it as [ {previous} ] [if]")

print(f"checked {checked} uses of [if] across {len(FILES)} files")

# --- second check: nothing may be defined inside a created data area ---
#
# "create X ... here X -" measures a data area by the dictionary pointer.
# Defining any word in between moves that pointer, so the measurement comes
# out long and the data after the definition is stranded past its own code.
# It compiles silently and faults at run time.

DEFINING = {":", "constant", "variable", "2variable", "value", "create",
            "buffer:", "aligned-buffer:", "defer", ":noname"}

areas = 0
for path in FILES:
    tokens = []
    for lineno, raw in enumerate(open(path), 1):
        for token in strip_strings(strip_comments(raw)).split():
            tokens.append((lineno, token))

    for index, (lineno, token) in enumerate(tokens):
        if token != "create":
            continue
        if index + 1 >= len(tokens):
            continue
        name = tokens[index + 1][1]
        # every later "here <name> -" measures this area, and each one has
        # to be clear of definitions all the way back to the create
        for probe in range(index + 2, len(tokens) - 2):
            if (tokens[probe][1] == "here"
                    and tokens[probe + 1][1] == name
                    and tokens[probe + 2][1] == "-"):
                areas += 1
                between = tokens[index + 2:probe]
                for ln, t in between:
                    if t in DEFINING:
                        problems.append(
                            f"{path}:{ln}: {t!r} defines a word between "
                            f"'create {name}' and the 'here {name} -' at "
                            f"line {tokens[probe][0]} that measures it, "
                            f"which moves the dictionary pointer and makes "
                            f"the measurement wrong")

print(f"checked {areas} created data area(s) measured with 'here'")
if problems:
    print(f"{len(problems)} problem(s):")
    for p in problems:
        print("  " + p)
    sys.exit(1)
print("PASS: every [if] inside a definition takes a bracketed flag")
