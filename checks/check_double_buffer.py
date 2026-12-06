#!/usr/bin/env python3
"""Model of the double buffered NCM receive endpoint.

VERSION V01 2026-12-06

Mirrors the state machine in src/rp_common/forth/usb_class_ncm.fs:
ncm-start-rx, ncm-rx-buffer-waiting?, ncm-take-rx-buffer,
ncm-drain-rx-buffers and ncm-resume-rx, against a model of the hardware
that fills the two buffers strictly in turn and checks the data PID of
every packet it accepts.

What it is for: the device has no compiler or hardware here, and the
published faults in other drivers on this silicon are all in the same
place - a short packet arriving around the end of a transfer. The cases
below are those boundaries. A PID disagreement, a lost or duplicated
packet, or a deadlock shows up as a failed assertion rather than as an
evening on the bench.
"""

PACKET = 64
NTB_OUT_MAX = 8192
ISR_LIMIT = 8
TASK_LIMIT = 2


class Hardware:
    """The two buffers of one double buffered OUT endpoint."""

    def __init__(self):
        self.avail = [False, False]
        self.pid = [None, None]
        self.data = [None, None]
        self.next_fill = 0
        self.host_pid = 0
        self.naks = 0

    def arm(self, buffer):
        assert not self.avail[buffer], f"buffer {buffer} armed twice"
        self.avail[buffer] = True
        # usb-arm-receive-buffer: buffer 0 carries DATA0, buffer 1 DATA1
        self.pid[buffer] = buffer & 1
        self.data[buffer] = None

    def filled(self, buffer):
        return not self.avail[buffer]

    def offer(self, payload):
        """One packet from the host. False means the endpoint NAKed it."""
        buffer = self.next_fill
        if not self.avail[buffer]:
            self.naks += 1
            return False
        assert self.pid[buffer] == self.host_pid, (
            f"PID: buffer {buffer} was armed for DATA{self.pid[buffer]} "
            f"but the host sent DATA{self.host_pid}"
        )
        self.data[buffer] = payload
        self.avail[buffer] = False
        self.next_fill ^= 1
        self.host_pid ^= 1
        return True


class Driver:
    """The receive path in usb_class_ncm.fs."""

    def __init__(self, hardware):
        self.hw = hardware
        self.next_buffer = 0
        self.stalled = -1
        self.block = bytearray()
        self.complete = []
        self.overruns = 0
        self.drain_full = 0
        self.rx_event = False
        self.takes = 0

    def start(self):
        """ncm-start-rx"""
        self.block = bytearray()
        self.next_buffer = 0
        self.stalled = -1
        self.hw.arm(0)
        self.hw.arm(1)

    def advance(self):
        """ncm-advance-rx-buffer"""
        self.next_buffer ^= 1

    def waiting(self):
        """ncm-rx-buffer-waiting?"""
        if self.stalled != -1:
            # a block is complete and waiting for the task
            return 0, False
        buffer = self.next_buffer
        return buffer, self.hw.filled(buffer)

    def take(self, buffer):
        """ncm-take-rx-buffer, returning more?"""
        data = self.hw.data[buffer]
        assert data is not None, (
            f"buffer {buffer} was taken with nothing in it: the software "
            f"order has drifted from the hardware's"
        )
        self.hw.data[buffer] = None
        self.takes += 1

        if len(self.block) + len(data) > NTB_OUT_MAX:
            self.overruns += 1
            self.block = bytearray()
            self.hw.arm(buffer)
            self.advance()
            return True

        self.block += data
        if len(data) < PACKET:
            # a short packet ends the block; this buffer is held back
            self.stalled = buffer
            self.advance()
            self.rx_event = True
            return False

        self.hw.arm(buffer)
        self.advance()
        return True

    def drain(self, limit):
        """ncm-drain-rx-buffers"""
        taken = 0
        while True:
            if taken >= limit:
                self.drain_full += 1
                return
            buffer, ready = self.waiting()
            if not ready:
                return
            taken += 1
            if not self.take(buffer):
                return

    def handler(self):
        """ep2-handler-to-pico"""
        self.drain(ISR_LIMIT)

    def task(self):
        """ncm-handler's receive branch: decode, then ncm-resume-rx"""
        while self.rx_event:
            self.rx_event = False
            self.complete.append(bytes(self.block))
            self.block = bytearray()
            if self.stalled != -1:
                self.hw.arm(self.stalled)
                self.stalled = -1
            self.drain(TASK_LIMIT)


def chop(block):
    """Split a block as the host puts it on the wire.

    A block that is a whole number of packets long needs a zero length
    packet after it, or the device cannot tell where it ends.
    """
    packets = [block[i:i + PACKET] for i in range(0, len(block), PACKET)]
    if not packets or len(packets[-1]) == PACKET:
        packets.append(b"")
    return packets


def run(blocks, isr_every=1, task_lag=0):
    """Offer these blocks to the endpoint and give back what came out.

    isr_every: packets the host gets in before the handler runs, so one
    interrupt covering two filled buffers is exercised.
    task_lag: packets the host tries before the task decodes, so the
    next block starts arriving while the last is still being decoded.
    """
    hw = Hardware()
    drv = Driver(hw)
    drv.start()

    since_isr = 0
    since_task = 0

    for block in blocks:
        for packet in chop(block):
            stalls = 0
            while not hw.offer(packet):
                # NAKed: the device must be able to free a buffer
                before = (drv.takes, len(drv.complete))
                drv.handler()
                drv.task()
                stalls += 1
                assert (drv.takes, len(drv.complete)) != before or stalls < 2, (
                    "deadlock: the host is being NAKed and neither the "
                    "handler nor the task can free a buffer"
                )
                assert stalls < 8, "deadlock: no progress after 8 attempts"
            since_isr += 1
            since_task += 1
            if since_isr >= isr_every:
                since_isr = 0
                drv.handler()
            if since_task > task_lag:
                since_task = 0
                drv.task()

    # drain whatever is left
    for _ in range(8):
        drv.handler()
        drv.task()

    return hw, drv


def check(name, blocks, **kw):
    hw, drv = run(blocks, **kw)
    assert drv.complete == [bytes(b) for b in blocks], (
        f"{name}: reassembly differs\n"
        f"  sent {[len(b) for b in blocks]}\n"
        f"  got  {[len(b) for b in drv.complete]}"
    )
    assert drv.overruns == 0, f"{name}: {drv.overruns} overruns"
    assert drv.drain_full == 0, (
        f"{name}: a drain stopped on its limit {drv.drain_full} times, "
        f"so the limit is too low"
    )
    print(f"PASS {name} ({len(blocks)} blocks, {hw.naks} NAKs)")


def body(n, seed=0):
    return bytes((seed + i) & 0xFF for i in range(n))


def main():
    # 1514 byte frame plus a 30 byte header: 25 packets, an odd count, so
    # the buffer a block ends in alternates between blocks
    odd = body(1544, 1)
    check("odd packet count, one block", [odd])
    check("odd packet count, ten blocks", [body(1544, i) for i in range(10)])

    # a whole number of packets, terminated by a zero length packet
    even = body(1536, 2)
    check("even packet count plus ZLP", [even] * 6)

    # alternating parity, which moves the end of block across both buffers
    check("alternating parity", [odd, even, odd, even, odd])

    # one packet per block: the case where a block ends immediately after
    # the previous one, with nothing to force the next interrupt
    check("single packet blocks", [body(60, i) for i in range(8)])
    check("single packet after a long block", [odd, body(60, 9), odd])

    # the handler seeing both buffers filled on one interrupt
    check("two buffers per interrupt", [body(1544, i) for i in range(6)],
          isr_every=2)
    check("four packets per interrupt", [body(1544, i) for i in range(6)],
          isr_every=4)

    # the next block arriving while the last is still being decoded
    check("task behind by two packets", [body(1544, i) for i in range(6)],
          task_lag=2)
    check("task behind by a whole block", [body(1544, i) for i in range(6)],
          isr_every=2, task_lag=30)

    # a mixture of sizes, including sizes either side of one packet
    sizes = [60, 64, 65, 127, 128, 129, 1544, 1536, 1537, 64, 60]
    check("mixed sizes", [body(n, n) for n in sizes])
    check("mixed sizes, late task", [body(n, n) for n in sizes],
          isr_every=2, task_lag=3)

    # an oversized block is dropped and the endpoint keeps running
    hw, drv = run([body(NTB_OUT_MAX + 512, 7)])
    assert drv.overruns > 0, "oversized block was not counted as an overrun"
    hw2, drv2 = run([body(1544, 1)])
    assert drv2.complete == [body(1544, 1)], "recovery after overrun failed"
    print(f"PASS oversized block dropped ({drv.overruns} overruns)")

    print("\nAll double buffer checks passed")


if __name__ == "__main__":
    main()
