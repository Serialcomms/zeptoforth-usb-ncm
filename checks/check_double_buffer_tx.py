#!/usr/bin/env python3
"""Model of the double buffered transmit path.

VERSION V04 2026-12-07

Mirrors usb-send-packet-count, usb-send-packet-bytes,
usb-send-packet-buffer, usb-fill-next-send-packet,
usb-start-double-buffered-send and usb-continue-double-buffered-send in
src/rp_common/forth/usb_core.fs, against a model of the hardware that
sends from its two buffers in turn and checks the data PID of every
packet against the host's running toggle.

The part worth checking is the toggle across transfers. A bulk endpoint's
data toggle does not restart with each transfer, so a block of 25 packets
leaves the next block starting on the other buffer and the other PID. Get
that wrong and the host discards everything, which looks like a dead link
rather than a sequencing fault.
"""

MAX = 64


class Hardware:
    """The two buffers of one double buffered IN endpoint."""

    def __init__(self):
        self.buffer = [None, None]
        self.next_send = 0
        self.host_pid = 0
        self.sent = []
        self.naks = 0

    def arm(self, buffer, pid, data):
        assert self.buffer[buffer] is None, (
            f"buffer {buffer} was armed while the hardware still had it"
        )
        assert len(data) <= MAX, f"{len(data)} bytes will not fit a packet"
        self.buffer[buffer] = (pid, data)

    def send(self):
        """The host asks for a packet. None means the endpoint NAKed."""
        buffer = self.next_send
        if self.buffer[buffer] is None:
            self.naks += 1
            return None
        pid, data = self.buffer[buffer]
        assert pid == self.host_pid, (
            f"PID: buffer {buffer} carried DATA{pid} but the host expected "
            f"DATA{self.host_pid} (packet {len(self.sent)} of the stream)"
        )
        self.buffer[buffer] = None
        self.next_send ^= 1
        self.host_pid ^= 1
        self.sent.append(data)
        return buffer

    def idle(self):
        return self.buffer == [None, None]


class Driver:
    """The transmit path in usb_core.fs."""

    def __init__(self, hardware, drain=True, idle_guard=True):
        # drain=False is the first version of this code, kept to show what
        # it does: one completion counted per interrupt.  idle_guard=False
        # is the second version: a spurious event after the final packet
        # re-applied the parity rotation.
        self.drain = drain
        self.idle_guard = idle_guard
        self.hw = hardware
        self.total_bytes = 0
        self.source = b""
        self.packets_total = 0
        self.packets_filled = 0
        self.packets_done = 0
        self.packet_parity = 0
        self.busy = False

    def packet_count(self, nbytes):
        """usb-send-packet-count"""
        return (nbytes + MAX) // MAX

    def packet_bytes(self, index):
        """usb-send-packet-bytes"""
        remaining = self.total_bytes - index * MAX
        return min(remaining, MAX) if remaining > 0 else 0

    def packet_buffer(self, index):
        """usb-send-packet-buffer"""
        return (self.packet_parity + index) & 1

    def fill_next(self):
        """usb-fill-next-send-packet"""
        index = self.packets_filled
        if index >= self.packets_total:
            return False
        nbytes = self.packet_bytes(index)
        data = self.source[index * MAX:index * MAX + nbytes]
        assert len(data) == nbytes
        buffer = self.packet_buffer(index)
        # usb-arm-send-buffer takes the PID from the buffer, not the index
        self.hw.arm(buffer, buffer & 1, data)
        self.packets_filled += 1
        return True

    def start(self, source):
        """usb-start-double-buffered-send"""
        self.busy = True
        self.source = source
        self.total_bytes = len(source)
        self.packets_filled = 0
        self.packets_done = 0
        self.packets_total = self.packet_count(len(source))
        self.fill_next()
        self.fill_next()

    def buffer_done(self, buffer):
        """endpoint-buffer-done?: the hardware has cleared AVAILABLE"""
        return self.hw.buffer[buffer] is None

    def completion(self):
        """usb-continue-double-buffered-send

        One call can stand for both buffers having been taken:
        USB_BUFFER_STATUS carries one bit per endpoint, not one per
        buffer, and the handler clears the bits it read before
        dispatching. So everything finished is counted here, not one
        packet per call.

        The same coalescing can set the bit again for a completion a
        previous call already drained, so an event can arrive with the
        transfer already over; the guard keeps it from re-applying the
        parity rotation, which for an odd packet count flips the parity
        and arms the buffer the hardware is not waiting for.
        """
        if self.idle_guard and self.packets_done >= self.packets_total:
            return False
        while self.packets_done < self.packets_filled:
            buffer = self.packet_buffer(self.packets_done)
            if not self.buffer_done(buffer):
                break
            self.packets_done += 1
            self.fill_next()
            if not self.drain:
                break
        if self.packets_done >= self.packets_total:
            self.packet_parity = (
                self.packet_parity + self.packets_total) & 1
            self.busy = False
            return True
        return False


def send_block(hw, drv, source, host_lag=0):
    """Put one block through, returning the packets it became.

    host_lag: how many further packets the host takes before the
    interrupt is serviced. The handler is called once however many were
    taken, which is the point: the status register cannot say how many.
    """
    first = len(hw.sent)
    drv.start(source)
    while True:
        taken = 0
        for _ in range(host_lag + 1):
            if hw.send() is None:
                break
            taken += 1
        # The interrupt fires because the hardware finished with a buffer.
        # With nothing armed it finishes with nothing and raises nothing,
        # so there is no later call to pick up a completion missed here:
        # the endpoint stays busy and the transfer never ends.
        assert taken > 0, (
            "stalled: nothing is armed, so no further interrupt will "
            f"arrive - {drv.packets_done} of {drv.packets_total} packets "
            f"counted done, {drv.packets_filled} given to the hardware"
        )
        if drv.completion():
            break
    assert hw.idle(), "a buffer was left armed after the block finished"
    return hw.sent[first:]


def check(name, blocks, host_lag=0):
    hw = Hardware()
    drv = Driver(hw)
    for block in blocks:
        packets = send_block(hw, drv, block, host_lag)

        expected = drv.packet_count(len(block))
        assert len(packets) == expected, (
            f"{name}: {len(block)} bytes became {len(packets)} packets, "
            f"expected {expected}"
        )
        assert b"".join(packets) == block, (
            f"{name}: {len(block)} bytes did not reassemble"
        )
        # a block that is a whole number of packets long must end in a
        # zero length packet, and one that is not must not
        if len(block) % MAX == 0:
            assert len(packets[-1]) == 0, (
                f"{name}: {len(block)} bytes divides exactly but the last "
                f"packet carried {len(packets[-1])} bytes"
            )
        else:
            assert len(packets[-1]) > 0, (
                f"{name}: {len(block)} bytes does not divide exactly but "
                f"ended in a zero length packet"
            )
        for packet in packets[:-1]:
            assert len(packet) == MAX, (
                f"{name}: a packet before the last carried {len(packet)}"
            )
    print(f"PASS {name} ({len(blocks)} blocks, {len(hw.sent)} packets, "
          f"{hw.naks} NAKs)")


def body(n, seed=0):
    return bytes((seed + i) & 0xFF for i in range(n))


def main():
    # 1514 byte frame in an NTB: 25 packets, an odd count, so every block
    # leaves the next one starting on the other buffer and the other PID
    odd = body(1544, 1)
    check("odd packet count, one block", [odd])
    check("odd packet count, twenty blocks", [body(1544, i) for i in range(20)])

    # a whole number of packets, so a zero length packet ends it: 25 again
    check("even length plus ZLP", [body(1536, i) for i in range(10)])

    # alternating, which is where a parity carried wrongly shows up
    check("alternating parity", [odd, body(1536, 2)] * 6)

    # a 60 byte acknowledgement: one packet, so every block flips parity
    check("single packet blocks", [body(60, i) for i in range(12)])

    # exactly one packet long, so two packets with the zero length one
    check("exactly one packet", [body(64, i) for i in range(8)])

    # lengths either side of every boundary that matters
    sizes = [1, 63, 64, 65, 127, 128, 129, 60, 1514, 1536, 1544, 8192]
    check("mixed lengths", [body(n, n) for n in sizes])
    check("mixed lengths twice over", [body(n, n) for n in sizes] * 2)

    # the host draining both buffers before software services either
    check("host ahead by one", [body(1544, i) for i in range(8)], host_lag=1)
    check("host ahead by two", [body(1544, i) for i in range(8)], host_lag=2)
    check("mixed lengths, host ahead", [body(n, n) for n in sizes],
          host_lag=1)

    # the packet count formula on its own
    drv = Driver(Hardware())
    for nbytes, expected in ((0, 1), (1, 1), (63, 1), (64, 2), (65, 2),
                             (127, 2), (128, 3), (1536, 25), (1544, 25),
                             (1545, 25), (1600, 26)):
        got = drv.packet_count(nbytes)
        assert got == expected, (
            f"packet count: {nbytes} bytes gave {got}, expected {expected}")
    print("PASS packet count including the terminating zero length packet")

    # counting one completion per interrupt wedges the endpoint.  A 60 byte
    # acknowledgement in a 90 byte block is two packets, both armed before
    # the host takes either, so one interrupt covers both and the second is
    # never counted: packets-done never reaches packets-total and the
    # endpoint stays busy for good.
    hw = Hardware()
    drv = Driver(hw, drain=False)
    try:
        send_block(hw, drv, body(90, 3), host_lag=1)
    except AssertionError as caught:
        assert "stalled" in str(caught), caught
        print("PASS one completion per interrupt stalls, as it did on hardware")
    else:
        raise AssertionError(
            "counting one completion per interrupt should have stalled")

    # a spurious completion event after a transfer is over must change
    # nothing: the status bit can be set again for a completion already
    # drained.  Before the guard it re-applied the parity rotation, and an
    # odd packet count then armed the buffer the hardware was not waiting
    # for: nothing was ever sent again.  Found on hardware as 64 byte
    # frames (two packets, even, a no-op rotation) echoing sustained while
    # anything larger (odd counts) wedged with transmit never ready.
    hw = Hardware()
    drv = Driver(hw)
    send_block(hw, drv, body(1544, 5))          # 25 packets, odd
    parity = drv.packet_parity
    assert not drv.completion(), "a spurious event claimed a transfer over"
    assert drv.packet_parity == parity, "a spurious event moved the parity"
    send_block(hw, drv, body(1544, 6))          # must still go through
    print("PASS spurious completion event after a transfer is ignored")

    hw = Hardware()
    drv = Driver(hw, idle_guard=False)
    send_block(hw, drv, body(1544, 5))
    drv.completion()                            # flips parity: 25 is odd
    try:
        send_block(hw, drv, body(1544, 6))
    except AssertionError as caught:
        assert "stalled" in str(caught), caught
        print("PASS unguarded spurious event wedges, as it did on hardware")
    else:
        raise AssertionError(
            "a spurious event without the guard should have wedged")

    # the start is two fills on a task with the completion handler filling
    # too.  Unmasked, the first buffer can complete while the second fill
    # is between reading its index and arming: the handler fills the same
    # index itself, the hardware sends it and moves on, and the task then
    # re-arms a buffer whose turn has passed.  The hardware waits for the
    # other buffer, which is never armed.  Only blocks of three or more
    # packets are exposed, the handler having nothing to fill on shorter
    # ones, which matched the hardware: 64 byte frames echoed sustained,
    # larger sizes wedged.  usb-start-double-buffered-send now masks
    # interrupts across the start; the model's start() is atomic, so every
    # check above covers the masked form, and this one replays the torn
    # interleave by hand to show what the mask prevents.
    hw = Hardware()
    drv = Driver(hw)
    source = body(300, 7)                       # five packets
    drv.busy = True
    drv.source = source
    drv.total_bytes = len(source)
    drv.packets_filled = 0
    drv.packets_done = 0
    drv.packets_total = drv.packet_count(len(source))
    drv.fill_next()                             # task arms buffer 0
    assert hw.send() == 0                       # a hot host takes it at once
    index = drv.packets_filled                  # task reads index 1 and is
    drv.completion()                            # preempted: ISR fills index 1
    assert hw.send() == 1                       # which the host also takes
    nbytes = drv.packet_bytes(index)            # task resumes its own fill
    stale = drv.packet_buffer(index)
    hw.arm(stale, stale & 1, source[index * MAX:index * MAX + nbytes])
    assert not drv.completion(), "the wedged transfer claimed to finish"
    assert drv.packets_done == 1 and drv.packets_total == 5
    before = hw.naks
    assert hw.send() is None, "the hardware should be waiting for buffer 0"
    assert hw.naks == before + 1
    assert not drv.completion(), "nothing can complete: wedged for good"
    print("PASS torn start wedges the endpoint, which the mask prevents")

    print("\nAll transmit double buffer checks passed")


if __name__ == "__main__":
    main()
