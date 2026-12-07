#!/usr/bin/env python3

# VERSION V03 2026-12-07
#
# Host side of the double buffered loopback.  Derived from
# pico-examples/usb/device/dev_lowlevel/dev_lowlevel_loopback.py,
# Copyright (c) 2020 Raspberry Pi (Trading) Ltd, BSD-3-Clause.
#
# sudo pip3 install pyusb
#
# Writes blocks of several lengths, reads each one back, and compares. The
# lengths are chosen around the places where the packet arithmetic changes:
# either side of one packet, either side of two, and exact multiples, where
# the block ends on a zero length packet rather than a short one.

import sys

import usb.core
import usb.util

PACKET = 64

# the device's own buffer, MAX_BLOCK in dev_dbuf.c
MAX_BLOCK = 512

LENGTHS = [
    1, 63, 64, 65,
    127, 128, 129,
    191, 192, 193,
    256, 320, 384, 448, MAX_BLOCK,
]


def find_device():
    dev = usb.core.find(idVendor=0x0000, idProduct=0x0001)
    if dev is None:
        raise SystemExit("device not found: is dev_dbuf running?")
    cfg = dev.get_active_configuration()
    intf = cfg[(0, 0)]
    outep = usb.util.find_descriptor(
        intf,
        custom_match=lambda e:
            usb.util.endpoint_direction(e.bEndpointAddress) ==
            usb.util.ENDPOINT_OUT)
    inep = usb.util.find_descriptor(
        intf,
        custom_match=lambda e:
            usb.util.endpoint_direction(e.bEndpointAddress) ==
            usb.util.ENDPOINT_IN)
    if outep is None or inep is None:
        raise SystemExit("could not find both endpoints")
    return outep, inep


def body(n):
    return bytes((i * 7 + n) & 0xFF for i in range(n))


def one(outep, inep, n):
    sent = body(n)
    outep.write(sent)
    # A block that is a whole number of packets long needs a zero length
    # packet after it, or the device cannot tell where it ends: there is no
    # short packet to mark it. libusb sends exactly what it is given, so
    # this has to be explicit.
    if n % PACKET == 0:
        outep.write(b"")
    got = bytes(inep.read(n, timeout=2000))
    # A block that is a whole number of packets long comes back with a
    # zero length packet after it, for the same reason one is sent: the
    # device cannot otherwise say where the block ends.  Take it, or it
    # is still in flight when the next write starts and the two sides
    # deadlock, each waiting for the other.
    if n % PACKET == 0:
        tail = inep.read(PACKET, timeout=2000)
        assert len(tail) == 0, f"expected a zero length packet, got {len(tail)} bytes"
    if got != sent:
        where = next((i for i in range(min(len(got), len(sent)))
                      if got[i] != sent[i]), min(len(got), len(sent)))
        raise SystemExit(
            f"{n} bytes: got {len(got)} back, first difference at {where}")
    return n


def perf(outep, inep, mode, count):
    """Time one direction on its own.

    sink: write count bytes as fast as the device will take them; it
    counts and discards, so this is the OUT packet rate with nothing else
    on the bus.  source: read count bytes it generates, the same for IN.
    """
    import struct
    import time
    # whole packets only, so the device is never waiting on a delimiter
    count = max(PACKET, count - count % PACKET)
    outep.write(b"PERF" + mode.encode() + struct.pack("<I", count))
    start = time.monotonic()
    if mode == "R":
        chunk = 16384
        sent = 0
        while sent < count:
            n = min(chunk, count - sent)
            outep.write(body_at(sent, n), timeout=10000)
            sent += n
        done = bytes(inep.read(4, timeout=10000))
        elapsed = time.monotonic() - start
        assert done == b"DONE", done
    else:
        got = 0
        while got < count:
            got += len(inep.read(min(16384, count - got), timeout=10000))
        elapsed = time.monotonic() - start
    rate = count / elapsed
    print(f"{'OUT to device' if mode == 'R' else 'IN from device':14s}"
          f" {count} bytes in {elapsed:.3f} s"
          f" = {rate / 1000:.0f} kB/s, {rate * 8 / 1e6:.2f} Mbit/s"
          f" ({rate / PACKET:.0f} packets/s,"
          f" {1e6 / (rate / PACKET):.0f} us per packet)")


def body_at(offset, n):
    # whatever repeats cheaply; the device does not check it
    return bytes(((offset + i) * 7 + 1) & 0xFF for i in range(n))


def main():
    outep, inep = find_device()
    if len(sys.argv) >= 2 and sys.argv[1] in ("--sink", "--source", "--perf"):
        count = int(sys.argv[2]) if len(sys.argv) > 2 else 1 << 20
        if sys.argv[1] in ("--sink", "--perf"):
            perf(outep, inep, "R", count)
        if sys.argv[1] in ("--source", "--perf"):
            perf(outep, inep, "W", count)
        print("read the device's UART for the interrupt counts")
        return
    lengths = LENGTHS if len(sys.argv) < 2 else [int(a) for a in sys.argv[1:]]
    total = 0
    for n in lengths:
        if n > MAX_BLOCK:
            print(f"skipping {n}: larger than the device's buffer")
            continue
        total += one(outep, inep, n)
        print(f"ok {n:4d} bytes"
              f"  ({-(-(n + 1) // PACKET) if n % PACKET else n // PACKET + 1}"
              f" packets including any terminator)")
    print(f"\n{len(lengths)} blocks, {total} bytes, all echoed back intact")
    print("read the device's UART for the interrupt and buffer counts")


if __name__ == "__main__":
    main()
