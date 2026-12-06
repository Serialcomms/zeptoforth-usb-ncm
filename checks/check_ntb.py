#!/usr/bin/env python3
"""Model the NTB-16 encode and decode in usb_class_ncm.fs and exercise it.

The Forth builds blocks holding one datagram and reads blocks holding any
number, so both directions are modelled: frames are round-tripped through
the encoder and decoder, blocks built the way a host builds them are
decoded, and malformed blocks are checked to be rejected without reading
outside the receive buffer.

This models the control flow, not the compiled Forth.
"""

NTH16_SIGNATURE = 0x484D434E  # "NCMH"
NDP16_SIGNATURE = 0x304D434E  # "NCM0"

NTH16_SIGNATURE_OFF = 0
NTH16_HEADER_LENGTH = 4
NTH16_SEQUENCE = 6
NTH16_BLOCK_LENGTH = 8
NTH16_NDP_INDEX = 10
NTH16_SIZE = 12

NDP16_SIGNATURE_OFF = 0
NDP16_LENGTH = 4
NDP16_NEXT_INDEX = 6
NDP16_FIRST_ENTRY = 8
NDP16_ENTRY_SIZE = 4
NDP16_MIN_SIZE = NDP16_FIRST_ENTRY + NDP16_ENTRY_SIZE
NDP16_ONE_DATAGRAM_SIZE = NDP16_FIRST_ENTRY + NDP16_ENTRY_SIZE * 2

NCM_MAX_RX_NDPS = 8
NCM_MAX_SEGMENT_SIZE = 1514
NCM_DATA_PACKET_SIZE = 64
NTB_IN_MAX = 6144
IN_MAX_DATAGRAMS = 8
NCM_NTB_MIN_SIZE = 2048
NTB_OUT_MAX = 8192

RX_BUFFER_SIZE = NTB_OUT_MAX

# usb_ncm_frame.fs: how many frames the receive queue holds
RX_FRAME_COUNT = 8


class OutOfBounds(Exception):
    """A read outside the receive buffer: the Forth would read adjacent RAM."""


class Buffer:
    """The receive buffer, which refuses reads outside itself so that a
    model run proves the Forth's bounds checks actually hold."""

    def __init__(self, data, size=RX_BUFFER_SIZE):
        self.size = size
        self.data = bytearray(size)
        self.data[:len(data)] = data

    def _check(self, off, n):
        if off < 0 or off + n > self.size:
            raise OutOfBounds(f"read {n} bytes at {off}, buffer is {self.size}")

    def u32(self, off):
        self._check(off, 4)
        return int.from_bytes(self.data[off:off + 4], "little")

    def u16(self, off):
        self._check(off, 2)
        return int.from_bytes(self.data[off:off + 2], "little")

    def slice(self, off, n):
        self._check(off, n)
        return bytes(self.data[off:off + n])


class Decoder:
    def __init__(self):
        self.frames = []
        self.errors = 0

    # : ncm-nth16-valid?
    def nth16_valid(self, buf, received):
        if received < NTH16_SIZE:
            return False
        return (buf.u32(NTH16_SIGNATURE_OFF) == NTH16_SIGNATURE
                and buf.u16(NTH16_HEADER_LENGTH) == NTH16_SIZE
                and buf.u16(NTH16_BLOCK_LENGTH) > NTH16_SIZE
                and buf.u16(NTH16_BLOCK_LENGTH) <= received)

    # : ncm-datagram-valid?
    def datagram_valid(self, index, length, block):
        return (length > 0
                and length <= NCM_MAX_SEGMENT_SIZE
                and index >= NTH16_SIZE
                and index + length <= block)

    # : ncm-ndp-in-block?
    def ndp_in_block(self, ndp, block):
        return ndp >= NTH16_SIZE and ndp + NDP16_MIN_SIZE <= block

    # : ncm-walk-ndp
    def walk_ndp(self, buf, ndp, block):
        ndp_length = buf.u16(ndp + NDP16_LENGTH)
        next_ndp = buf.u16(ndp + NDP16_NEXT_INDEX)
        entry, more = NDP16_FIRST_ENTRY, True

        if ndp_length < NDP16_MIN_SIZE or ndp + ndp_length > block:
            self.errors += 1
            next_ndp, more = 0, False

        while more and entry + NDP16_ENTRY_SIZE <= ndp_length:
            index = buf.u16(ndp + entry)
            length = buf.u16(ndp + entry + 2)
            if index == 0 and length == 0:
                more = False
            elif self.datagram_valid(index, length, block):
                self.frames.append(buf.slice(index, length))
                entry += NDP16_ENTRY_SIZE
            else:
                self.errors += 1
                more = False
        return next_ndp

    # : ncm-decode-rx-ntb
    #
    # buffer_size is the receive buffer the block has to sit inside.  It
    # defaults to ours, which is what the receive checks want; the
    # transmit checks stand this in for the host and pass the size we
    # advertise to it instead.
    def decode(self, data, received=None, buffer_size=RX_BUFFER_SIZE):
        received = len(data) if received is None else received
        buf = Buffer(data, buffer_size)
        if not self.nth16_valid(buf, received):
            self.errors += 1
            return
        block = buf.u16(NTH16_BLOCK_LENGTH)
        ndp = buf.u16(NTH16_NDP_INDEX)
        guard = NCM_MAX_RX_NDPS
        while ndp != 0 and guard > 0:
            if self.ndp_in_block(ndp, block):
                if buf.u32(ndp + NDP16_SIGNATURE_OFF) == NDP16_SIGNATURE:
                    ndp = self.walk_ndp(buf, ndp, block)
                else:
                    self.errors += 1
                    ndp = 0
            else:
                self.errors += 1
                ndp = 0
            guard -= 1


# : ncm-align4
def align_ndp(off):
    return (off + 3) & ~3


# : ncm-ndp-length
def ndp_length(datagrams):
    return NDP16_FIRST_ENTRY + NDP16_ENTRY_SIZE * (datagrams + 1)


class TxBlock:
    """The Forth transmit path: ncm-begin-tx-ntb, ncm-add-tx-datagram and
    ncm-send-tx-ntb, which pack several datagrams into one block."""

    def __init__(self, limit=NTB_IN_MAX, max_datagrams=IN_MAX_DATAGRAMS):
        self.limit = limit
        self.max_datagrams = max_datagrams
        self.buf = bytearray(limit)
        self.begin()

    # : ncm-begin-tx-ntb
    def begin(self):
        self.entries = []
        self.payload_end = NTH16_SIZE

    # : ncm-tx-next-offset
    def next_offset(self):
        return align_ndp(self.payload_end)

    # : ncm-datagram-valid?
    def valid(self, length):
        return 0 < length <= NCM_MAX_SEGMENT_SIZE

    # : ncm-datagram-fits?
    def fits(self, length):
        ndp = align_ndp(self.next_offset() + length)
        return ndp + ndp_length(len(self.entries) + 1) <= self.limit

    # : ncm-add-tx-datagram -- returns consumed?
    def add(self, frame):
        if not self.valid(len(frame)):
            return True
        if len(self.entries) >= self.max_datagrams:
            return False
        if not self.fits(len(frame)):
            return False
        off = self.next_offset()
        self.buf[off:off + len(frame)] = frame
        self.entries.append((off, len(frame)))
        self.payload_end = off + len(frame)
        return True

    # : ncm-send-tx-ntb
    def send(self, sequence=0):
        if not self.entries:
            return None
        ndp = align_ndp(self.next_offset())
        total = ndp + ndp_length(len(self.entries))
        b = self.buf
        b[ndp:total] = bytes(total - ndp)
        b[0:4] = NTH16_SIGNATURE.to_bytes(4, "little")
        b[4:6] = NTH16_SIZE.to_bytes(2, "little")
        b[6:8] = sequence.to_bytes(2, "little")
        b[8:10] = total.to_bytes(2, "little")
        b[10:12] = ndp.to_bytes(2, "little")
        b[ndp:ndp + 4] = NDP16_SIGNATURE.to_bytes(4, "little")
        b[ndp + 4:ndp + 6] = ndp_length(len(self.entries)).to_bytes(2, "little")
        b[ndp + 6:ndp + 8] = (0).to_bytes(2, "little")
        pos = ndp + NDP16_FIRST_ENTRY
        for index, length in self.entries:
            b[pos:pos + 2] = index.to_bytes(2, "little")
            b[pos + 2:pos + 4] = length.to_bytes(2, "little")
            pos += NDP16_ENTRY_SIZE
        return bytes(b[:total])


# : usb-ncm-pump-tx -- fill one block from a queue of frames
def pump_tx(frames, sequence=0):
    """Returns the block built and the frames left queued."""
    block = TxBlock()
    block.begin()
    queue = list(frames)
    while queue:
        if not block.add(queue[0]):
            break
        queue.pop(0)
    return block.send(sequence), queue


# : ncm-send-frame
def build_tx_ntb(frame, sequence=0):
    block = TxBlock()
    if not block.add(frame):
        return None
    return block.send(sequence)


def build_tx_ntb_longhand(frame, sequence=0):
    ndp = align_ndp(NTH16_SIZE + len(frame))
    total = ndp + NDP16_ONE_DATAGRAM_SIZE
    if total > NTB_IN_MAX:
        return None
    b = bytearray(total)
    b[0:4] = NTH16_SIGNATURE.to_bytes(4, "little")
    b[4:6] = NTH16_SIZE.to_bytes(2, "little")
    b[6:8] = sequence.to_bytes(2, "little")
    b[8:10] = total.to_bytes(2, "little")
    b[10:12] = ndp.to_bytes(2, "little")
    b[NTH16_SIZE:NTH16_SIZE + len(frame)] = frame
    b[ndp:ndp + 4] = NDP16_SIGNATURE.to_bytes(4, "little")
    b[ndp + 4:ndp + 6] = NDP16_ONE_DATAGRAM_SIZE.to_bytes(2, "little")
    b[ndp + 6:ndp + 8] = (0).to_bytes(2, "little")
    b[ndp + 8:ndp + 10] = NTH16_SIZE.to_bytes(2, "little")
    b[ndp + 10:ndp + 12] = len(frame).to_bytes(2, "little")
    # the terminating entry stays zero
    return bytes(b)


def host_ntb(frames, ndp_gap=0, sequence=0):
    """A block the way a host packs several datagrams: datagrams laid end
    to end from offset 12, then one pointer table after them."""
    body = bytearray()
    entries = []
    off = NTH16_SIZE
    for f in frames:
        entries.append((off, len(f)))
        body += f
        off += len(f)
    ndp = align_ndp(off) + ndp_gap
    ndp = align_ndp(ndp)
    ndp_len = NDP16_FIRST_ENTRY + NDP16_ENTRY_SIZE * (len(frames) + 1)
    total = ndp + ndp_len
    b = bytearray(total)
    b[0:4] = NTH16_SIGNATURE.to_bytes(4, "little")
    b[4:6] = NTH16_SIZE.to_bytes(2, "little")
    b[6:8] = sequence.to_bytes(2, "little")
    b[8:10] = total.to_bytes(2, "little")
    b[10:12] = ndp.to_bytes(2, "little")
    b[NTH16_SIZE:NTH16_SIZE + len(body)] = body
    b[ndp:ndp + 4] = NDP16_SIGNATURE.to_bytes(4, "little")
    b[ndp + 4:ndp + 6] = ndp_len.to_bytes(2, "little")
    b[ndp + 6:ndp + 8] = (0).to_bytes(2, "little")
    pos = ndp + NDP16_FIRST_ENTRY
    for index, length in entries:
        b[pos:pos + 2] = index.to_bytes(2, "little")
        b[pos + 2:pos + 4] = length.to_bytes(2, "little")
        pos += NDP16_ENTRY_SIZE
    return bytes(b)


def segment(block):
    """How the transmit path sends a block: 64 bytes at a time, with a zero
    length packet where the block is a whole number of packets long."""
    packets = [block[i:i + NCM_DATA_PACKET_SIZE]
               for i in range(0, len(block), NCM_DATA_PACKET_SIZE)]
    if len(block) % NCM_DATA_PACKET_SIZE == 0:
        packets.append(b"")
    return packets


def reassemble(packets):
    """How the receive path assembles one: append until a packet is short."""
    out = bytearray()
    for p in packets:
        out += p
        if len(p) < NCM_DATA_PACKET_SIZE:
            return bytes(out)
    return bytes(out)


failures = []


def check(label, got, want):
    ok = got == want
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}"
          + ("" if ok else f": {got!r} wanted {want!r}"))
    if not ok:
        failures.append(label)


def frame(n, tag=0xC0):
    return bytes((tag + i) & 0xFF for i in range(n))


print("round trip through the encoder and decoder:")
for n in (1, 14, 46, 60, 64, 100, 512, 1500, 1514):
    block = build_tx_ntb(frame(n), sequence=n)
    d = Decoder()
    d.decode(block)
    check(f"{n:>4} byte frame", (d.frames, d.errors), ([frame(n)], 0))
print()

print("the encoder's block is laid out as the parameters promise:")
for n in (1, 60, 61, 62, 63, 1514):
    block = build_tx_ntb(frame(n))
    ndp = int.from_bytes(block[10:12], "little")
    check(f"{n:>4} byte frame: table four byte aligned", ndp % 4, 0)
    check(f"{n:>4} byte frame: wBlockLength is the real length",
          int.from_bytes(block[8:10], "little"), len(block))
print()

print("the size gate in ncm-send-frame:")


# the length test inside : ncm-send-frame, before the builder is reached
def send_frame_accepts(n):
    return 0 < n <= NCM_MAX_SEGMENT_SIZE


check("a zero length frame is refused", send_frame_accepts(0), False)
check("1514 bytes is accepted", send_frame_accepts(1514), True)
check("1515 bytes is refused", send_frame_accepts(1515), False)
check("the largest accepted frame builds a block",
      build_tx_ntb(frame(1514)) is not None, True)
check("and that block is well within the buffer",
      len(build_tx_ntb(frame(1514))) <= NTB_IN_MAX, True)
print()

print("the builder's own limit, which the size gate keeps out of reach:")
# A block carries the header, the datagrams on four byte boundaries, then
# the table: align4(12 + 1514) = 1528 a frame, so four maximum length
# frames reach 6076 and the table takes it to 6104, inside 6144.
check("a maximum length frame fits an empty block",
      build_tx_ntb(frame(NCM_MAX_SEGMENT_SIZE)) is not None, True)
check("the limit is above any frame the gate lets through",
      NTB_IN_MAX > NTH16_SIZE + NCM_MAX_SEGMENT_SIZE + ndp_length(1), True)

full = [frame(NCM_MAX_SEGMENT_SIZE)] * 5
block, left = pump_tx(full)
d = Decoder()
d.decode(block, buffer_size=NTB_IN_MAX)
check("four maximum length frames go in one block",
      (len(d.frames), d.errors), (4, 0))
check("the fifth stays queued for the next block", len(left), 1)
check("the block stays inside the limit", len(block) <= NTB_IN_MAX, True)

print()
print("transmit: several datagrams in one block")

for sizes in ([60], [60, 60], [64, 128, 256], [60, 1514, 61, 1513],
              [1, 2, 3, 5, 7, 11, 13, 17], [1514] * 4):
    frames = [frame(n) for n in sizes]
    block, left = pump_tx(frames)
    d = Decoder()
    d.decode(block, buffer_size=NTB_IN_MAX)
    check(f"{len(sizes)} datagrams, sizes {sizes[:4]}{'...' if len(sizes) > 4 else ''}",
          (d.frames, d.errors, left), (frames, 0, []))

block, _ = pump_tx([frame(61), frame(62)])
ndp = int.from_bytes(block[10:12], "little")
check("the table lands on a four byte boundary", ndp % 4, 0)
check("the block length matches what was built",
      int.from_bytes(block[8:10], "little"), len(block))

# more frames than the table is sized for, all small enough to fit by size
many = [frame(60)] * (IN_MAX_DATAGRAMS + 3)
block, left = pump_tx(many)
d = Decoder()
d.decode(block, buffer_size=NTB_IN_MAX)
check("the table bound caps the datagrams in a block",
      (len(d.frames), len(left)), (IN_MAX_DATAGRAMS, 3))

# an unsendable frame must not stall the ones behind it
block, left = pump_tx([frame(60), bytes(0), frame(61)])
d = Decoder()
d.decode(block, buffer_size=NTB_IN_MAX)
check("an empty frame is dropped rather than refused",
      (d.frames, left), ([frame(60), frame(61)], []))
block, left = pump_tx([frame(60), frame(2000), frame(61)])
d = Decoder()
d.decode(block, buffer_size=NTB_IN_MAX)
check("an oversized frame is dropped rather than refused",
      (d.frames, left), ([frame(60), frame(61)], []))

# the host may ask for less than we advertise
small = TxBlock(limit=NCM_NTB_MIN_SIZE)
small.begin()
taken = 0
while small.add(frame(NCM_MAX_SEGMENT_SIZE)):
    taken += 1
check("a host selected size bounds the block",
      len(small.send()) <= NCM_NTB_MIN_SIZE, True)
check("one maximum frame still fits the smallest block", taken, 1)
print()

print("segment and reassemble, as USB carries it:")
for n in (1, 48, 1514):
    block = build_tx_ntb(frame(n))
    packets = segment(block)
    check(f"{n:>4} byte frame survives {len(packets)} packets",
          reassemble(packets), block)
# a block that is an exact multiple of 64 needs the zero length packet
sizes = {len(build_tx_ntb(frame(n))): n for n in range(1, 200)}
exact = [length for length in sizes if length % NCM_DATA_PACKET_SIZE == 0]
check("some block length is an exact multiple of 64", len(exact) > 0, True)
for length in exact:
    n = sizes[length]
    block = build_tx_ntb(frame(n))
    packets = segment(block)
    check(f"{length} byte block ends with a zero length packet",
          packets[-1], b"")
    check(f"{length} byte block reassembles", reassemble(packets), block)
print()

print("blocks a host builds, with several datagrams:")
frames = [frame(60, 0x10), frame(100, 0x20), frame(1514, 0x30)]
d = Decoder()
d.decode(host_ntb(frames))
check("three datagrams in one block", (d.frames, d.errors), (frames, 0))

# What raising dwNtbOutMaxSize to 8192 lets the host do: pack as many
# maximum length frames as fit, which must not exceed the receive queue.
packed = [frame(NCM_MAX_SEGMENT_SIZE, 0x40 + i) for i in range(5)]
block = host_ntb(packed)
check("five maximum length frames fit a block", len(block) <= NTB_OUT_MAX, True)
check("and no more than the receive queue holds", len(packed) <= RX_FRAME_COUNT, True)
d = Decoder()
d.decode(block)
check("a fully packed block reassembles", (d.frames, d.errors), (packed, 0))

# one frame too many must not fit, so the queue bound cannot be exceeded
check("six do not fit", len(host_ntb(packed + [frame(NCM_MAX_SEGMENT_SIZE)])) > NTB_OUT_MAX,
      True)

d = Decoder()
d.decode(host_ntb([frame(60)], ndp_gap=16))
check("table placed further on in the block", (d.frames, d.errors),
      ([frame(60)], 0))

d = Decoder()
d.decode(host_ntb([]))
check("block with no datagrams", (d.frames, d.errors), ([], 0))
print()

print("malformed blocks are rejected, and none reads outside the buffer:")


def rejected(label, data, received=None, want_frames=None):
    d = Decoder()
    try:
        d.decode(data, received)
    except OutOfBounds as e:
        check(label + " (read outside the buffer!)", str(e), "no read")
        return
    if want_frames is None:
        check(label, (len(d.frames), d.errors > 0), (0, True))
    else:
        check(label, d.frames, want_frames)


good = build_tx_ntb(frame(60))

rejected("truncated to below a header", good[:8])
rejected("wrong block signature", b"XXXX" + good[4:])
rejected("wrong header length",
         good[:4] + (16).to_bytes(2, "little") + good[6:])
rejected("wBlockLength larger than what arrived",
         good[:8] + (4000).to_bytes(2, "little") + good[10:])
rejected("wBlockLength no larger than the header",
         good[:8] + (12).to_bytes(2, "little") + good[10:])
rejected("table offset past the block",
         good[:10] + (4000).to_bytes(2, "little") + good[12:])
rejected("table offset inside the header",
         good[:10] + (4).to_bytes(2, "little") + good[12:])
rejected("wrong table signature",
         good[:76] + b"XXXX" + good[80:] if len(good) > 80 else good)

ndp = int.from_bytes(good[10:12], "little")
rejected("table claims a length past the block",
         good[:ndp + 4] + (60000).to_bytes(2, "little") + good[ndp + 6:])
rejected("table claims a length below the minimum",
         good[:ndp + 4] + (4).to_bytes(2, "little") + good[ndp + 6:])
rejected("datagram index past the block",
         good[:ndp + 8] + (4000).to_bytes(2, "little") + good[ndp + 10:])
rejected("datagram index inside the header",
         good[:ndp + 8] + (2).to_bytes(2, "little") + good[ndp + 10:])
rejected("datagram runs off the end of the block",
         good[:ndp + 10] + (2000).to_bytes(2, "little") + good[ndp + 12:])
rejected("datagram longer than an Ethernet frame",
         good[:ndp + 10] + (1600).to_bytes(2, "little") + good[ndp + 12:])

# a table chain pointing at itself must stop at the guard, not spin
self_ref = bytearray(host_ntb([frame(60)]))
ndp = int.from_bytes(self_ref[10:12], "little")
self_ref[ndp + 6:ndp + 8] = ndp.to_bytes(2, "little")
d = Decoder()
d.decode(bytes(self_ref))
check("table chain pointing at itself stops at the guard",
      len(d.frames) <= NCM_MAX_RX_NDPS, True)

print()
if failures:
    print(f"FAIL: {len(failures)} check(s) failed")
    raise SystemExit(1)
print("PASS: all NTB checks")
