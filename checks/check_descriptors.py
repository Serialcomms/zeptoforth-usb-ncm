#!/usr/bin/env python3
"""Model zeptoforth's descriptor emission and check every class combination
usb_device.fs can be asked for.

usb_device.fs selects classes with the usb-cdc?, usb-msc? and usb-ncm?
constants, allocates interface numbers in order to the classes present, and
assembles the configuration descriptor from each present class's own
fragment. This models that and checks each combination is a well formed
descriptor set, and that the default combination is still byte-identical to
the descriptors the stack had before any of this work.
"""

import itertools

USB_DT_DEVICE, USB_DT_CONFIG = 1, 2
DT_INTERFACE, DT_ENDPOINT = 0x04, 0x05


class Dict:
    """The dictionary region a descriptor is laid down in."""

    def __init__(self):
        self.buf = bytearray()

    def here(self):
        return len(self.buf)

    def allot(self, n):
        self.buf.extend(b"\x00" * n)

    def c(self, byte):
        self.buf.append(byte & 0xFF)

    # : :desc ( desc-id -- desc-start ) here 1 allot swap c, ;
    # : ;desc ( desc-start -- ) here over - swap ccurrent! ;
    def desc(self, desc_id, *bytes_, allot=0):
        start = self.here()
        self.allot(1)
        self.c(desc_id)
        self.allot(allot)
        for b in bytes_:
            self.c(b)
        self.buf[start] = self.here() - start


# --- constants the class files define ---
CDC = dict(interfaces=2, data_ep=1, notify_ep=3, data_mps=64, notify_mps=16)
MSC = dict(interfaces=1, data_ep=4, data_mps=64)
NCM = dict(interfaces=2, data_ep=2, notify_ep=5, data_mps=64, notify_mps=16,
           notify_interval=16, max_segment=1514, alt_idle=0, alt_active=1)

MAC_STRING_INDEX = 4   # after manufacturer, product and serial


def cdc_fragment(d, first):
    data = first + 1
    d.desc(11, first, CDC["interfaces"], 0x02, 0x02, 0x00, 0x00)
    d.desc(4, first, 0x00, 0x01, 0x02, 0x02, 0x00, 0x00)
    d.desc(0x24, 0x00, 0x20, 0x01)
    d.desc(0x24, 0x02, 0x06)
    d.desc(0x24, 0x06, first, data)
    d.desc(0x24, 0x01, 0x01, data)
    d.desc(5, CDC["notify_ep"] | 0x80, 0x03, CDC["notify_mps"], 0x00, 0xFF)
    d.desc(4, data, 0x00, 0x02, 0x0A, 0x00, 0x00, 0x00)
    d.desc(5, CDC["data_ep"] | 0x80, 0x02, CDC["data_mps"], 0x00, 0x00)
    d.desc(5, CDC["data_ep"], 0x02, CDC["data_mps"], 0x00, 0x00)


def msc_fragment(d, first):
    d.desc(4, first, 0x00, 0x02, 0x08, 0x06, 0x50, 0x00)
    d.desc(5, MSC["data_ep"] | 0x80, 0x02, MSC["data_mps"], 0x00, 0x00)
    d.desc(5, MSC["data_ep"], 0x02, MSC["data_mps"], 0x00, 0x00)


def ncm_fragment(d, first, mac_index):
    data = first + 1
    seg = NCM["max_segment"]
    d.desc(11, first, NCM["interfaces"], 0x02, 0x0D, 0x00, 0x00)
    d.desc(4, first, 0x00, 0x01, 0x02, 0x0D, 0x00, 0x00)
    d.desc(0x24, 0x00, 0x20, 0x01)
    d.desc(0x24, 0x06, first, data)
    d.desc(0x24, 0x0F, mac_index, 0x00, 0x00, 0x00, 0x00,
           seg & 0xFF, (seg >> 8) & 0xFF, 0x00, 0x00, 0x00)
    d.desc(0x24, 0x1A, 0x00, 0x01, 0x00)
    d.desc(5, NCM["notify_ep"] | 0x80, 0x03, NCM["notify_mps"], 0x00,
           NCM["notify_interval"])
    d.desc(4, data, NCM["alt_idle"], 0x00, 0x0A, 0x00, 0x01, 0x00)
    d.desc(4, data, NCM["alt_active"], 0x02, 0x0A, 0x00, 0x01, 0x00)
    d.desc(5, NCM["data_ep"], 0x02, NCM["data_mps"], 0x00, 0x00)
    d.desc(5, NCM["data_ep"] | 0x80, 0x02, NCM["data_mps"], 0x00, 0x00)


def interface_numbers(cdc, msc, ncm):
    """The constant chain in usb_device.fs: each class takes its interfaces
    after the one before it, and an absent class takes none."""
    cdc_first = 0
    msc_first = cdc_first + (CDC["interfaces"] if cdc else 0)
    ncm_first = msc_first + (MSC["interfaces"] if msc else 0)
    total = ncm_first + (NCM["interfaces"] if ncm else 0)
    return cdc_first, msc_first, ncm_first, total


def build_config(cdc, msc, ncm):
    cdc_first, msc_first, ncm_first, total = interface_numbers(cdc, msc, ncm)
    d = Dict()
    d.desc(USB_DT_CONFIG, total, 0x01, 0x00, 0x80, 0xFA, allot=2)
    if cdc:
        cdc_fragment(d, cdc_first)
    if msc:
        msc_fragment(d, msc_first)
    if ncm:
        ncm_fragment(d, ncm_first, MAC_STRING_INDEX)
    size = len(d.buf)
    d.buf[2] = size & 0xFF          # wTotalLength, patched as the Forth does
    d.buf[3] = (size >> 8) & 0xFF
    return d.buf, total, (cdc_first, msc_first, ncm_first)


def original_config():
    """The descriptors as usb_core_and_cdc.fs emitted them, before the
    split: a static block with the console and mass storage."""
    d = Dict()
    d.desc(USB_DT_CONFIG, 0x03, 0x01, 0x00, 0x80, 0xFA, allot=2)
    d.desc(11, 0x00, 0x02, 0x02, 0x02, 0x00, 0x00)
    d.desc(4, 0x00, 0x00, 0x01, 0x02, 0x02, 0x00, 0x00)
    d.desc(0x24, 0x00, 0x20, 0x01)
    d.desc(0x24, 0x02, 0x06)
    d.desc(0x24, 0x06, 0x00, 0x01)
    d.desc(0x24, 0x01, 0x01, 0x01)
    d.desc(5, 0x83, 0x03, 0x10, 0x00, 0xFF)
    d.desc(4, 0x01, 0x00, 0x02, 0x0A, 0x00, 0x00, 0x00)
    d.desc(5, 0x81, 0x02, 0x40, 0x00, 0x00)
    d.desc(5, 0x01, 0x02, 0x40, 0x00, 0x00)
    d.desc(4, 0x02, 0x00, 0x02, 0x08, 0x06, 0x50, 0x00)
    d.desc(5, 0x84, 0x02, 0x40, 0x00, 0x00)
    d.desc(5, 0x04, 0x02, 0x40, 0x00, 0x00)
    size = len(d.buf)
    d.buf[2] = size & 0xFF
    d.buf[3] = (size >> 8) & 0xFF
    return d.buf


def walk(buf):
    """Return (interfaces, endpoints, ok) by walking the descriptor chain as
    a host enumerator does."""
    interfaces, endpoints, off = [], [], 0
    while off < len(buf):
        length, dtype = buf[off], buf[off + 1]
        if length == 0:
            return interfaces, endpoints, False
        if dtype == DT_INTERFACE:
            interfaces.append(dict(number=buf[off + 2], alt=buf[off + 3],
                                   endpoints=buf[off + 4], cls=buf[off + 5]))
        elif dtype == DT_ENDPOINT:
            endpoints.append(buf[off + 2])
        off += length
    return interfaces, endpoints, off == len(buf)


def declared_endpoint_counts(buf):
    """bNumEndpoints against the endpoint descriptors that actually follow."""
    out, expected, counted, off = [], None, 0, 0
    while off < len(buf):
        length, dtype = buf[off], buf[off + 1]
        if dtype == DT_INTERFACE:
            if expected is not None:
                out.append((expected, counted))
            expected, counted = buf[off + 4], 0
        elif dtype == DT_ENDPOINT:
            counted += 1
        off += length
    if expected is not None:
        out.append((expected, counted))
    return out


problems = []


def check(cdc, msc, ncm):
    label = "+".join(n for n, on in
                     (("cdc", cdc), ("msc", msc), ("ncm", ncm)) if on)
    buf, total, firsts = build_config(cdc, msc, ncm)
    interfaces, endpoints, chain_ok = walk(buf)

    def fail(msg):
        problems.append(f"{label}: {msg}")

    if not chain_ok:
        fail("descriptor chain does not end on the buffer")
    if buf[4] != total:
        fail(f"bNumInterfaces {buf[4]} != {total}")
    if int.from_bytes(buf[2:4], "little") != len(buf):
        fail("wTotalLength does not match the real length")

    # interface numbers must be 0..total-1 with no gaps
    numbers = sorted({i["number"] for i in interfaces})
    if numbers != list(range(total)):
        fail(f"interface numbers {numbers} are not 0..{total - 1}")

    # endpoint addresses unique, and only from the selected classes
    if len(endpoints) != len(set(endpoints)):
        fail("an endpoint address is used more than once")
    allowed = set()
    if cdc:
        allowed |= {CDC["data_ep"], CDC["data_ep"] | 0x80,
                    CDC["notify_ep"] | 0x80}
    if msc:
        allowed |= {MSC["data_ep"], MSC["data_ep"] | 0x80}
    if ncm:
        allowed |= {NCM["data_ep"], NCM["data_ep"] | 0x80,
                    NCM["notify_ep"] | 0x80}
    stray = set(endpoints) - allowed
    if stray:
        fail("endpoints from an unselected class: "
             + " ".join(f"0x{a:02x}" for a in sorted(stray)))

    for want, got in declared_endpoint_counts(buf):
        if want != got:
            fail(f"bNumEndpoints {want} but {got} endpoint descriptors")

    # the NCM data interface is the only one with two alternate settings
    if ncm:
        data = firsts[2] + 1
        alts = sorted(i["alt"] for i in interfaces if i["number"] == data)
        if alts != [0, 1]:
            fail(f"NCM data interface alternate settings {alts} != [0, 1]")
        for i in interfaces:
            if i["number"] == data and i["alt"] == 0 and i["endpoints"] != 0:
                fail("NCM alternate setting 0 should carry no endpoints")
            if i["number"] == data and i["alt"] == 1 and i["endpoints"] != 2:
                fail("NCM alternate setting 1 should carry two endpoints")
    for i in interfaces:
        if i["number"] != (firsts[2] + 1 if ncm else -1) and i["alt"] != 0:
            fail(f"interface {i['number']} has an unexpected alternate setting")

    eps = " ".join(f"0x{a:02x}" for a in endpoints)
    print(f"  {label:<15} {len(buf):>4} bytes  {total} interfaces  {eps}")
    return buf


print("every class combination usb_device.fs can be asked for:")
built = {}
for cdc, msc, ncm in itertools.product((True, False), repeat=3):
    if not (cdc or msc or ncm):
        continue           # rejected at compile time by usb_device.fs
    if not cdc and False:  # a USB console needs CDC; also rejected there
        continue
    built[(cdc, msc, ncm)] = check(cdc, msc, ncm)

print()
print("interface numbering per combination:")
for key in sorted(built, reverse=True):
    cdc, msc, ncm = key
    c, m, n, t = interface_numbers(cdc, msc, ncm)
    label = "+".join(x for x, on in
                     (("cdc", cdc), ("msc", msc), ("ncm", ncm)) if on)
    parts = []
    if cdc:
        parts.append(f"cdc {c}-{c + CDC['interfaces'] - 1}")
    if msc:
        parts.append(f"msc {m}")
    if ncm:
        parts.append(f"ncm {n}-{n + NCM['interfaces'] - 1}")
    print(f"  {label:<15} {', '.join(parts)}  (total {t})")

print()
original = original_config()
default = built[(True, True, False)]
if default == original:
    print(f"PASS: the default combination (cdc+msc, {len(default)} bytes) is "
          "byte-identical to the descriptors before the split")
else:
    problems.append("the default combination is no longer byte-identical "
                    "to the original descriptors")

# the CDC fragment must be the same bytes wherever it appears
cdc_only = built[(True, False, False)]
for key, buf in built.items():
    if key[0] and buf[9:9 + 66] != cdc_only[9:9 + 66]:
        problems.append(f"CDC bytes differ in {key}")

print()
if problems:
    print(f"FAIL: {len(problems)} problem(s)")
    for p in problems:
        print("  " + p)
    raise SystemExit(1)
print("PASS: all combinations are well formed descriptor sets")
