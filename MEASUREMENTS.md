# Throughput measurements

Figures for USB CDC-NCM on an RP2350 at 150 MHz, 16 MiB board, against a
Linux host over a direct link. Kept because the numbers took a long time
to establish and several plausible explanations for them turned out to be
wrong.

## HTTP, a 23 KiB file served from FAT32 over the block store

Measured with `curl`, ten runs, and `tcpdump -ttt` on the host.

| change | page time |
| --- | --- |
| starting point | ~1180 ms |
| several recently used sectors remembered in `find-block` | ~550 ms |
| waking a sender when its data is acknowledged (upstream item 5) | ~450 ms |
| storing the byte in place in the HTTP emit hook (upstream item 6) | ~365 ms |
| four hint slots rather than one | **~300 ms** |

The read path went 754 ms to 85 ms across those changes, and `open` from
23 ms to 7 ms. Every chunk ends up costing the same: the cold first read
and the chunk crossing a cluster boundary were both single-slot eviction,
not inherent cost.

## iperf2 receive, no filesystem in the path

`iperf -c <device> -t 10` on the host, device running `iperf::iperf-rx`.

| build | throughput |
| --- | --- |
| before the receive loop was correct | 43 Kbit/s |
| loop fixed, 3000 byte window | 217 KB/s |
| 6000 byte window | 268 KB/s |
| out NTB 8192 rather than 2048 | no change |
| CDC and MSC removed, NCM alone | **246 KB/s, 1.97 Mbit/s** |

The out NTB size made no difference because the host never packs two
frames into a block: receive frames and receive blocks come out equal.

## Where a received frame's time goes

`usb-ncm-frame::usb-ncm-stage-report.` over 2125 frames, NCM alone. The
five totals sum to 10771 ms against a 10642 ms run, so the breakdown
accounts for the transfer rather than leaving a remainder.

| stage | per frame | |
| --- | --- | --- |
| notify | 0.36 ms | completion interrupt to the class task running |
| decode | 0.24 ms | NTB parsing |
| handoff | 0.10 ms | queue to the stack taking it |
| process | 0.49 ms | zeptoIP's own work on the frame |
| **rest** | **3.88 ms** | the stack finishing to the next frame arriving |

Device-side work is 1.19 ms of 5.07 ms, 23%. zeptoIP's packet processing
is half a millisecond. The remaining 76% is waiting, and since zeptoIP
acknowledges every frame rather than every second one, that wait contains
a transmit.

## Where a transmitted frame's time goes

2490432 bytes in 10419 ms, 239 KB/s, 2020 frames received and 2018 sent:
zeptoIP acknowledges every frame, so each one received produces one sent.

| stage | per frame | |
| --- | --- | --- |
| queue | 0.65 ms | zeptoIP handing it over to the class task taking it |
| fill | 0.34 ms | moving it into the block and writing the headers |
| send | 0.36 ms | `ncm-send-tx-ntb`, which arms the endpoint |

Only three of the four points on the path are reachable without
rebuilding the kernel, so the USB transfer itself is not included.

Device-side work across both directions is 2.61 ms of a 5.16 ms per-frame
budget, 51%. Before the transmit side was measured at all it looked like
23%.

The first split of the transmit build, in V03, divided all three stages
by one interval count and read 0.18 ms for the send. That was wrong. The
transmit handler runs twice per frame - once when zeptoIP queues a frame,
once more when the endpoint completes and the queue is already empty -
and `ncm-send-tx-ntb` returns at once on an empty block, so the average
mixed 2018 real sends with 2009 early returns. V04 counts each stage over
its own intervals.

An empty block is never transmitted, so the second pump costs a task wake
and nothing on the bus.

### The stages measure their own contents, mostly

None of the three figures is justified by the work named against it. The
fill stage moves 60 bytes and updates three variables; 0.34 ms is around
51000 cycles at 150 MHz. So either the code is slow or the windows are
charging themselves for something else: the class task alternates receive
and transmit in one loop, and an interrupt landing inside a window is
charged to that window.

The empty pump cycle settles it. `ncm-send-tx-ntb` returns on its first
line when the block carries nothing, so that interval holds two systick
reads and a comparison, and V05 times it as a control.

| | per interval | |
| --- | --- | --- |
| none | 0.077 ms | the control: an interval with nothing in it |
| send | 0.354 ms | 4.6 times the control |

So there is real signal in the stages. Taking the floor off: queue 0.56,
fill 0.27, send 0.28, and 1.11 ms rather than 1.34 ms a transmitted
frame.

The floor is a lower bound on the artifact and not a measurement of it.
0.077 ms is 11500 cycles for two variable reads and a comparison, which
is itself far too long, so something lands inside even an empty window
and will land more often inside a longer one. The correction below is
therefore the most that can be claimed, not the truth.

### This corrects the 8.2 ms figure

The HTTP work measured 8.2 ms a segment transmitting, independent of
segment size, and that was read as the cost of putting a frame on the
wire. It is not. The device-side cost of a transmit is 1.35 ms; the rest
of the 8.2 ms was waiting.

So the transmit path is not slow in the way the earlier note implies. The
transmit problem is that a sender does not keep the window full - one
segment per round trip where `send-packet?` permits sixteen - which is a
different defect with a different fix, and the two were being treated as
one.

Receive and transmit therefore have separate limits:

- receive is bound by per-frame work, now about half of it measured, plus
  the USB transfer of a full size frame
- transmit is bound by the window never being filled, not by per-frame
  cost

## Both endpoints single buffered was the whole of it

The receive side was measured at 0.21 ms a 64 byte packet against about
50 us of bus time, and giving the receive endpoint its second hardware
buffer took a run from 239 to 281 KB/s. The time it recovered was the
unexplained part of the per-frame budget, 2.65 ms down to 1.62 ms, which
is what the diagnosis predicted.

| | before | after |
| --- | --- | --- |
| unexplained, per frame | 2.65 ms | 1.62 ms |
| device work, per frame | 2.59 ms | 2.86 ms |
| per-frame budget | 5.24 ms | 4.48 ms |
| device share | 49% | 64% |

Two stages improved beyond the headline, floor corrected: transmit fill
0.27 to 0.12 ms and transmit send 0.28 to 0.13 ms. Those windows had been
absorbing stall time, which is why neither was justified by the work in
it. Two got worse: transmit queue 0.56 to 0.71 ms and process 0.52 to
0.73 ms. The handler now takes up to two buffers an entry, so it holds
the core longer and the class task waits longer to be scheduled. The
measurement floor itself rose from 0.077 to 0.119 ms, which says more
interrupt activity lands inside every window.

### The transmit stages were measured on acknowledgements

The transmit figures in this file were all taken while receiving, where
every transmitted frame is a 60 byte acknowledgement. That is one packet.
They say nothing about a full size frame, which is 25 packets, and should
not be read as the cost of transmitting data.

The HTTP send path gives that figure, and it is in upstream note 7: 8.2
ms a segment, holding across a 2.2 times change in segment size. Fitting
that note's two measurements as a fixed cost per send call plus a cost
per segment gives 9.4 ms a segment and a fixed cost of -2.7 ms, zero
within the error. So it was per packet, not per call and not per byte: 25
packets at 0.34 ms is 8.5 ms against 8.2 ms measured.

The transmit endpoint now has two buffers for the same reason the receive
endpoint does. Not yet measured on hardware.

## Transmit, measured at last

2.65 MB in 10.0153 s, 271 KiB/s, reported by the host. The first
transmit measurement of the project: until the connect handshake was
fixed the client wrote into an endpoint still in TCP_SYN_SENT and
faulted. This is with the transmit endpoint still single buffered, so it
is the baseline the second buffer has to beat.

Working back from it, through 4096 byte writes of three segments each,
and 64 byte packets carrying a frame plus a 30 byte block header:

| | |
| --- | --- |
| per segment | 4.92 ms |
| per 64 byte packet | 0.217 ms |
| a full 1514 byte frame, 25 packets | 5.43 ms |

0.217 ms a packet against the 0.21 ms measured on the receive side. The
per packet cost is now confirmed from both directions independently, on
different code, which is the strongest evidence for it so far.

Transmit at 271 KiB/s beats receive's 239 KiB/s before its second buffer,
which looks odd until the reverse traffic is counted: a transmit test
carries only small acknowledgements back, while a receive test has the
device sending a frame for every frame it takes in.

### This corrects the 8.2 ms a segment figure again

A full frame transmits in 5.43 ms, not 8.2 ms. The mechanism in upstream
note 7 stands and is now measured twice, but that number was over
attributed to it: about 2.8 ms a segment of the HTTP measurement was
something else. It was taken on an older build, before the ACK wake and
the block path fix and with the receive window at 3000, and a 23 KB page
is only about 18 segments, so connection setup is amortised over very
few. Use 0.217 ms a packet, which is measured directly; do not use 8.2 ms
as the cost of transmitting a segment.

## What the levers did, and did not, do

Everything that gives more data per unit of work has failed to move the
number:

| lever | expected | measured |
| --- | --- | --- |
| TCP window 3000 to 6000 | about double | 23% |
| out NTB 2048 to 8192, five frames a block | large | nothing; never engages |
| in NTB batching, several frames a block | large | nothing; never engages |
| HTTP output buffer 512 to 4096 | fewer round trips | less than the round trip count suggested |
| CDC and MSC off the bus | unknown, suspected large | 2% |

Neither end ever batches, and for the same reason at both ends: a frame
takes milliseconds to put on the wire, so a queue drains faster than
anything can fill it. The effective round trip also grew with the window
rather than staying fixed — 13.8 ms at 3000, 22.4 ms at 6000 — which is
what a per-frame cost looks like, and it puts an asymptote near 340 KB/s
however large the window gets.

Neither direction is bound by how much data is in flight. Receive is
bound by per-frame work and the USB transfer; transmit is bound by never
filling the window. The per-frame cost is real but smaller than the 8.2 ms
figure suggested, as the transmit stages above show.

## Still open

- What costs 0.58 ms to assemble and submit a block carrying a 60 byte
  acknowledgement. Nothing read from the source accounts for it.
- The remaining 2.70 ms a frame, which needs the completion interrupt
  marked to separate the USB transfer from the host's turnaround.
- `allocate-tcp-connect-ipv4-endpoint` faults, so `iperf::iperf-tx` cannot
  run and the transmit direction has no equivalent figure.
- zeptoIP acknowledges every segment. RFC 1122 allows every second one.
- A sender does not keep the window full: one segment per round trip,
  where `send-packet?` permits sixteen, for no reason found in the source.

## Bare-metal packet-rate baseline (dev_dbuf V08, double-buffered, stall cleared)

Pimoroni Pico Plus 2, full-speed, 64-byte bulk, pyusb host, 1 MiB each way:

| path | us/packet | Mbit/s | % of 52.6 us bus ceiling |
|---|---|---|---|
| IN (device to host)  | 62 | 8.20 | 84% |
| OUT (host to device) | 95 | 5.37 | 55% |

Sink took 16392 interrupts for 16384 packets: unstalled, one interrupt per
packet; coalescing appears only when the handler falls behind (forced-stall
runs showed 2 buffers/interrupt sustained with zero loss). OUT is slower
than IN because OUT credit returns only after the ISR drains and re-arms,
so OUT carries the interrupt-to-rearm latency; IN buffers are pre-filled.
A slower ISR therefore costs the OUT direction most.

Context: C NCM stack 6-7 Mbit/s (79-92 us/packet equivalent) is close to
this raw packet rate - the NCM and IP layers add little. zeptoforth
single-buffered at 210-217 us/packet has roughly 2.2-3.4x the per-packet
cost of bare metal; the double-buffered kernel (257ee5f1, 21a197f2) is the
next measurement.

## C NCM frame-path baseline (ncm_raw 0x88B5 echo, lib_pico_usb_NCM_N2)

Pimoroni Pico Plus 2, Ubuntu cdc_ncm host, NTB 8192 in / 4096 out, transmit
queue 8192 (iperf-matched), eth_timing_host.py, window 8, 5 s a size. Echo
carries the full rate both ways at once.

| frame bytes | frames/s | kB/s each way | Mbit/s each way |
|---|---|---|---|
| 64   | 3875 | 248 | 1.98 |
| 256  | 1398 | 358 | 2.86 |
| 512  |  994 | 509 | 4.07 |
| 1024 |  573 | 587 | 4.69 |
| 1514 |  389 | 589 | 4.71 |

Zero corruption. At 1024+ bytes the aggregate (2 x 589 = 1178 kB/s) is 97%
of the 1216 kB/s full-speed bulk ceiling: the C frame path saturates the
bus. Small-frame rows are bound by the Python host tool, not the device.
Round trip with one frame in flight is ~1.6 ms at 64 bytes, dominated by
the host driver's NTB aggregation delay; it is a regression canary, not a
device figure.

The ladder so far: raw 64-byte bulk loopback 62 us in / 95 us out
(dev_dbuf); NCM frame echo bus-saturated at 1024+ bytes (this table); C
NCM plus lwIP iperf 6-7 Mbit/s one way; zeptoforth NCM plus zeptoIP iperf
2.2 Mbit/s. A zeptoforth frame echo measured with the same host tool slots
between the last two and splits Forth USB cost from zeptoIP cost.

### Console cost control (ncm_raw echo V02, UART console, no CDC on the bus)

Same figures as the CDC-console build to within noise (589 kB/s each way at
1024+). An idle CDC function costs nothing: with no terminal attached the
host submits no transfers to it. The ~11% console tax measured on the C
project applies to an active console - open terminal, status traffic. The
remaining ~3% to the 1216 kB/s ceiling is NTB headers and inter-transfer
scheduling.

Consequence for the Forth comparison: none in this test cycle - the
zeptoforth test builds use the UART console with no CDC function on the
bus, so their figures are as console-free as the C UART build's. The
active-console caveat applies when CDC console builds return later.

## zeptoforth NCM frame-path baseline (usb_ncm_frame_echo V01, kernel with idle guard + masked start)

Same board, host, tool and protocol as the C table above. Echo carries the
full rate both ways at once; no IP stack loaded.

| frame bytes | frames/s | kB/s each way | Mbit/s each way | % of C |
|---|---|---|---|---|
| 64   | 2075 | 133 | 1.06 | 54% |
| 256  | 1234 | 316 | 2.53 | 88% |
| 512  |  791 | 405 | 3.24 | 80% |
| 1024 |  460 | 471 | 3.77 | 80% |
| 1514 |  327 | 495 | 3.96 | 84% |

Zero problems at every size. At 1514 the aggregate (2 x 495 = 990 kB/s) is
81% of the bulk ceiling against C's 97%. Round trip beats the C stack at
every size (749 vs 1728 us at 64 bytes): one frame per block, sent at
once, against the C stack's aggregation. The 64-byte rows of both stacks
are bounded in part by the Python host tool.

Conclusion for the original performance question: the Forth USB/NCM frame
path is within about 16% of bare-metal C and moves 3.96 Mbit/s each way
simultaneously, while iperf over zeptoIP measured ~2.2 Mbit/s one way.
The gap to C at the frame layer is small; the gap above it is zeptoIP and
the frame-interface queues.

Getting here surfaced two kernel transmit bugs, both now fixed, both
model-pinned (checks/check_double_buffer_tx.py), both invisible below
three packets a block: a spurious completion event after a transfer
re-rotated the parity (odd packet counts wedge), and the unmasked start
raced the completion handler's fill (torn second fill re-arms a passed
buffer). Both wedged with transmit never ready.

## iperf on the fixed kernel: the ladder closes

Same board and host, kernel with the idle guard and masked start (both
frame-path wedges fixed), UART console, iperf over zeptoIP:

- device to host: 2.35 MB in 10.0 s = 1.97 Mbit/s (246 kB/s)
- host to device: 2.75 MB in 10.5 s = 2.19 Mbit/s (273 kB/s)

Within run variance of the single-buffered era (271/281 kB/s). The same
kernel's frame layer moves 3.96 Mbit/s each way simultaneously
(495 kB/s, table above), so the USB stack is no longer any part of the
iperf limit: zeptoIP uses about a quarter of the frame-layer capacity
under it. The levers are UPSTREAM_NOTES.md items 8 (polled queue
handoffs), 9 (endpoint lock held across build, checksum and queue wait),
10 (per-frame refresh walks), 11 (150 ms go-back-N, no fast retransmit)
and 12 (reopened window never announced).
