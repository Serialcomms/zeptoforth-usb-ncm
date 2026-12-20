# Notes for upstream

Defects found while bringing a new `<frame-interface>` (USB CDC-NCM) up
against the existing stack on an RP2350. All are independent of the frame
device and should reproduce on a Pico W.

Items 1 to 3 were reported first and **were addressed upstream in 787b11f6,
two of them completely**, for IPv6 as well as IPv4. What each of those
items says below is the state before that commit, kept as the record of
what was reported; the resolution is noted at the end of each.

Items 4 to 6 were found afterwards, while measuring HTTP throughput over
the NCM link, and are present in the current tree. They are independent of
one another and of the connection paths the earlier items cover. Items 5
and 6 each cost real time on every response; the measurements under them
are from serving a 23 KiB file to `curl` over the NCM link on an RP2350 at
150 MHz, with a packet capture on the host.

A seventh section records an unexplained measurement rather than a defect.

## Status against upstream fc6e0cc1 (2026-12-15)

| Item | State upstream |
| --- | --- |
| 17, mini-dictionary shadowing | Fixed in 0c94a262; seen working on an RP2350. |
| 19, `claim-lock` timeout | Fixed another way in 86f3dca5. One consequence remains: item 25. |
| 20, IPv4 TCP imbalances | The four measured ones fixed in 451e5e4e, with most of the further list. Still present: `resolve-dns-ipv4-addr` on a cached error; the DHCP option searches in `net_misc.fs` when the options run out; in `net_ipv6.fs` the router advertisement lifetime, one stray `and` (3388), `refresh-valid` without `self`, `2@ -1. <>` in `age-out-mac-addrs`, and `resolve-dns-ipv6-addr` on a cached error. |
| 21, HTTP task death | Taken in e53c21be, extended to `tcp_server.fs` and `tcp_client.fs`, reporting the exception on the error console. See item 26. |
| 22, `exception.fs` | Fixed in 451e5e4e. |
| 23, unterminated string | Still present, `net_ipv6.fs:6071`. |

Items 24 to 27 are new. This tree is upstream 337f9405 with the series of
`zeptoforth-usb-staging` branch `4_msc_tidy`; `net_ipv4.fs`, `lock.fs`
and `http_server.fs` are upstream's unchanged.

## 1. A TCP RST answering a SYN omits the ACK flag

`extra/rp_common/net/net_ipv4.fs`, `send-ipv4-rst-for-packet`.

A SYN arriving for a port with no listening endpoint is answered by
`process-ipv4-syn-packet` via `send-ipv4-rst-for-packet`, which builds the
segment as:

```forth
      prandom swap
      tcp-seq-no @ rev
      0
      TCP_RST
```

so the acknowledgement *number* is filled in from the incoming sequence
number while the ACK *flag* is left clear, and the sequence number is
random. `tcpdump` on the peer reports it as malformed:

```
10.42.0.124.80 > 10.42.0.1.55052: Flags [R], seq 2160768622,
    [ack 1739995423 != 0 while ACK flag not set], win 0, length 0
```

Linux discards such a segment, so `connect()` does not fail — it retries
until its own timeout. `curl` reports `Connection timed out` rather than
`Connection refused`, and the port looks unreachable rather than closed.
With `tcp-log?` being a `constant` rather than a `value` there is no
runtime logging to contradict that reading, which made a closed port
indistinguishable from a dropped frame for some time.

RFC 793 §3.4 (RFC 9293 §3.5.2) splits on whether the incoming segment
carries ACK:

- **No ACK in the incoming segment** — the reset has sequence number zero
  and the ACK flag set, acknowledging `SEG.SEQ + SEG.LEN`, with a SYN
  counting as one. This is the `process-ipv4-syn-packet` case.
- **ACK present** — the reset takes its sequence number from the incoming
  ACK field and does not set the ACK flag.

The current construction matches neither. The other three call sites
(`process-ipv4-syn-ack-packet`, `process-ipv4-fin-ack-packet` and
`send-ipv4-rst-for-ack`) all pass segments that do carry ACK, so for those
the flags are right but the sequence number should come from `tcp-ack-no`
rather than `prandom`; a random sequence number is outside the window the
peer will accept a reset in under RFC 5961.

Both branches need the incoming flags, available as `addr tcp-flags c@`
before `addr` is consumed by `tcp-seq-no @ rev`. Note that `tcp.` in
`net_misc.fs` reads these fields with `unaligned@` rather than `@`.

**Fixed in 787b11f6.** Rather than branch on the incoming flags, the SYN
case got a word of its own, `send-ipv4-rst-for-syn-packet`, reached from
`process-ipv4-syn-packet` and sending sequence number zero,
`tcp-seq-no @ rev 1+` as the acknowledgement and
`[ TCP_RST TCP_ACK or ] literal` as the flags. `send-ipv4-rst-for-packet`
keeps the remaining three call sites and now takes its sequence number
from `tcp-ack-no` instead of `prandom`. `send-ipv6-rst-for-syn-packet` is
the same change for IPv6. Splitting the word is tidier than the branch
suggested here. One cosmetic leftover: the ACK-bearing form still fills in
the acknowledgement field while leaving the flag clear, which a packet
capture will still remark on, though the field is ignored without the
flag.

## 2. A half-open connection pins an endpoint permanently

`extra/rp_common/net_tools/http_server.fs`, `http-main`.

The wait is unbounded while `http-start-set?` is false:

```forth
            self http-start-set? @ if
              self http-start @ close-delay + systick-counter - 0 max timeout !
            else
              no-timeout timeout !
            then
```

`http-start-set?` is set the first time the task wakes with the endpoint at
`TCP_ESTABLISHED` or `TCP_CLOSE_WAIT`, so an established connection that
then goes quiet is bounded by `close-delay` and is reaped correctly.

The window that is not bounded is `TCP_SYN_RECEIVED`.
`find-listen-ipv4-endpoint` accepts the SYN, moves the endpoint to
`TCP_SYN_RECEIVED` and calls `put-ready-endpoint`. The server task wakes,
finds a state that is neither `TCP_ESTABLISHED` nor `TCP_CLOSE_WAIT`, calls
`endpoint-done`, and — the state not being `TCP_CLOSED` — does not close
it. `http-start-set?` is still false, so it waits again with `no-timeout`.
A peer that sends a SYN and never completes the handshake leaves that
endpoint in `TCP_SYN_RECEIVED` indefinitely.

`try-ipv4-accept-endpoint` matches an endpoint already in
`TCP_SYN_RECEIVED` only on the same remote address and port, so a pinned
endpoint is not reusable by anything else.

`net-config::max-endpoints` is 4 and `http-server-count` is
`max-endpoints 1- 1 max`, so three such SYNs leave nothing listening. From
then on every connection attempt is answered by
`send-ipv4-rst-for-packet`, and with defect 1 above is not even reported as
refused. Recovery needs a reboot. That is three packets from anything that
can reach the port.

The timed-out branch in `http-main` already does the right thing — it
closes the endpoint and calls `init-http-state`, which re-listens — so a
bounded wait for the pre-established case looks sufficient, whether that is
`close-delay` or a separate establishment timeout.

**Fixed in 787b11f6**, by `close-delay`. The condition that stamps
`http-start` and sets `http-start-set?` now includes `TCP_SYN_RECEIVED`,
and is separated from the condition that goes on to receive data, which
still requires `TCP_ESTABLISHED` or `TCP_CLOSE_WAIT`. So the clock starts
when the SYN is accepted rather than when the handshake completes, and the
wait on the next pass is bounded. `systick-counter` counts tenths of a
millisecond, so `close-delay` of 50000 reaps a half-open endpoint after
five seconds — far longer than any real handshake, and quick enough that
three of them no longer disable the server.

## 3. A failed listen is silent

Same file, `init-http-state`:

```forth
          self http-port @ self http-interface @ allocate-tcp-listen-endpoint if
            self http-endpoint !
          else
            drop 0 self http-endpoint !
          then
```

When no endpoint is available the null is stored and the server starts
anyway. `start-server` returns normally and reports nothing, while
`http-main` then loops on `init-http-state` with no `pause` in that branch.
Surfacing the failure — a raise, or a count of servers that actually got an
endpoint — would make an exhausted pool visible where it happens rather
than as unexplained resets later. With defects 1 and 2 above this is the
difference between a diagnosable failure and a silent one.

**Partly addressed in 787b11f6.** That branch is now
`pause self init-http-state`, so a server that failed to listen no longer
spins without yielding. The failure is still silent: `start-server` returns
normally and reports nothing when no endpoint was available. With defect 2
fixed the pool now recovers on its own, so a silent failure is much less
likely to be permanent, which makes this the least pressing of the three.

## 4. TIME-WAIT re-sends an unsolicited ACK rather than answering a retransmitted FIN

`extra/rp_common/net/net_ipv4.fs`, `refresh-time-wait`, with
`add-time-wait` and `<time-wait>` alongside it.

A connection that has completed its FIN exchange is copied into the
time-wait list by `add-time-wait`. `refresh-time-wait` then walks that list
and, for every entry not yet expired, builds a bare ACK from the stored
sequence, acknowledgement and window values and sends it:

```forth
            time-wait time-wait-local-seq @
            time-wait time-wait-ack @
            time-wait time-wait-local-window @
            TCP_ACK
            time-wait time-wait-remote-mac-addr 2@
            self send-ipv4-basic-tcp
```

The whole loop is gated on `time-wait-interval-timeout`, so this repeats
every 250 ms (2500 tenths) until `time-wait-timeout` at 2.5 s (25000
tenths) retires the entry.

Nothing else reads the list. There is no lookup of an incoming segment
against it anywhere in the input path, so the list is write-only apart from
this timer.

`extra/rp_common/net/net_ipv6.fs` has the same construction, with the two
address fields added and `send-ipv6-basic-tcp` in place of
`send-ipv4-basic-tcp`, and likewise no input-side lookup. Both stacks are
affected and the suggested fix applies to each.

### What it looks like on the wire

With three successive `curl` fetches against the HTTP server, each
connection closes correctly — the device sends FIN, the peer replies
FIN/ACK, the device sends the final ACK — and each then produces this,
every 250 ms, nine times before the entry ages out:

```
 00:00:00.255588 IP 10.42.0.124.80 > 10.42.0.1.35488: Flags [.], ack 88, win 3000, length 0
 00:00:00.000120 IP 10.42.0.1.35488 > 10.42.0.124.80: Flags [R], seq 3784195397, win 0, length 0
```

The peer's reset is correct: it performed the second close, so on receiving
the device's final ACK it moved to CLOSED and has no connection left to
match. Each unsolicited ACK therefore draws one reset, and the resets are
not acted on.

With three connections closed the three sets interleave, and they interleave
with live traffic — during the third fetch the device stops to service the
two already-closed connections three times while a response is in flight.

The entries do expire on schedule, and the endpoint itself has already gone
to `TCP_CLOSED` and returned to the pool before any of this, so there is no
endpoint leak: `time-wait-count` is 8 and independent of `max-endpoints`.

### Why it is worth changing

RFC 9293 §3.10.7.1, and RFC 793 §3.5 before it, has TIME-WAIT acknowledge
an incoming segment and restart the 2×MSL timer — the ACK is a *response*
to the peer retransmitting its FIN, not something emitted on a timer.

The apparent purpose is to release a peer stuck in LAST-ACK after a lost
final ACK, which it does without needing input-side state. But it does not
cover the case it appears aimed at: a retransmitted FIN is never matched
against the time-wait list, so the peer's retransmission is not answered
from the stored values, and only a blindly timed ACK can coincide with it.

The cost is paid per closed connection whether or not anything was lost:
up to ten unsolicited ACKs and as many resets, nine of each in the capture
above. Over a USB frame interface each is its
own NTB with NTH16 and NDP16 framing and its own USB transfer, so the
per-packet overhead dominates the 54-byte segment. A page fetching ten
assets over ten connections adds roughly two hundred USB transfers carrying
nothing.

Two further points, both narrower:

- The ACK carries the connection's old sequence numbers and can be sent up
  to 2.5 s after close. A peer reusing the same four-tuple inside that
  window receives it on the new connection, where RFC 5961 has it answered
  with a challenge ACK or a reset.
- The list holds 8 entries and `add-time-wait` advances
  `time-wait-list-start` when full, so under load entries are discarded
  with no indication.

### Suggested fix

Two parts, neither large:

- Drop the `send-ipv4-basic-tcp` call from `refresh-time-wait`, leaving it
  to expire entries only. The aging logic works unchanged without it:
  `current` and `count` are both advanced before the expiry test, so the
  `else` branch stores the correct front-of-list position.
- On input, match the segment's four-tuple against the time-wait list
  before treating it as belonging to no connection. On a match carrying
  FIN, send the ACK from the stored values and reset that entry's
  `time-wait-start-time`; on a match carrying RST, retire the entry.

That makes the behaviour conformant, answers the lost-final-ACK case the
timer is standing in for, and removes the packets.

## 5. An acknowledgement does not wake a sender waiting on it

`extra/rp_common/net/net_ipv4.fs`, `process-ipv4-ack-established` and
`process-ipv4-ack-close-wait`.

`send-tcp-endpoint` sends every segment the window allows, and when
`endpoint-send-ready?` goes false it waits:

```forth
      endpoint endpoint-timeout@
      systick::systick-counter endpoint endpoint-timeout-start@ - -
      send-check-interval max
      endpoint swap [: task::timeout ! wait-endpoint ;] try
```

`wait-endpoint` takes `endpoint-sema`, and the timeout is at least
`send-check-interval`, 250 tenths or 25 ms.

The acknowledgement that releases it is handled by

```forth
    :noname { addr bytes endpoint self -- }
      addr bytes endpoint self process-ipv4-basic-ack
    ; define process-ipv4-ack-established
```

`process-ipv4-basic-ack` updates the send state through `endpoint-ack-in`,
which takes the endpoint lock and calls `ack-packets`. Nothing gives
`endpoint-sema`, so the waiting task is not woken. It sleeps out
`send-check-interval` and then finds the data was acknowledged 24.8 ms
earlier.

`TCP_SYN_SENT`, `TCP_SYN_RECEIVED` and `TCP_LAST_ACK` all wake the
endpoint by way of `put-ready-endpoint`. `TCP_ESTABLISHED` and
`TCP_CLOSE_WAIT`, the two states a server sends from, do not.

### Measured

Serving the file with a 4096 byte output buffer, the peer acknowledged
every segment within 0.13 ms with its window advertised at 65535, and
successive 4 KiB writes still left 44 to 86 ms apart, of which `read-file`
accounted for 12 ms. Page time was bimodal, clustering at 0.43 s and
0.60 s across ten runs with almost nothing between: one `send-check-interval`
sleep per write against two.

Adding `endpoint wake-endpoint` to both handlers removed the bimodality
and took the mean page time from 0.55 s to 0.45 s.

### Suggested fix

Give the semaphore in both handlers:

```forth
    :noname { addr bytes endpoint self -- }
      addr bytes endpoint self process-ipv4-basic-ack
      endpoint wake-endpoint
    ; define process-ipv4-ack-established
```

`wake-endpoint` rather than `put-ready-endpoint`, so that an endpoint
being driven without the endpoint process is not also marked pending. A
wake with nobody waiting leaves the semaphore counted, so a later
`wait-endpoint` returns at once; the send loop re-tests
`endpoint-send-done?` and `endpoint-send-ready?` and waits again, which is
the same tolerance `put-ready-endpoint` already relies on.

## 6. Redirected output is written a byte at a time

`extra/rp_common/net_tools/http_server.fs`, `do-http-emit`, and
`with-output` in `src/common/forth/console.fs`.

`with-output` hooks `emit`, `emit?` and `flush-console`. There is no hook
for `type`, so `type` on a redirected output calls the emit hook once per
byte, and a response served with `type` pays that for every byte of the
page. The hook was

```forth
      :noname { W^ c self -- }
        c 1 self add-output
      ; define do-http-emit
```

so each byte cost a bound closure call, a `W^` local frame, a class method
dispatch into `add-output`, and `add-output`'s own
`begin ... while ... move ... repeat` loop, to move one byte.

### Measured

A packet capture puts the time between the 4 KiB writes of a page, not in
the segments themselves. Subtracting the read, timed separately at 12 ms,
leaves a constant **37 ms per 4096 byte chunk, about 9 us a byte**.

Storing the byte where it goes instead:

```forth
      :noname { c self -- }
        self out-buffer-offset @ { offset }
        c self out-buffer offset + c!
        offset 1+ dup self out-buffer-offset !
        out-buffer-size = if self send-output then
      ; define do-http-emit
```

took that to **21 ms per chunk, 5.1 us a byte**, reproducibly across every
connection in a capture, and the page from 0.45 s to 0.365 s. The bound it
relies on is the one `add-output` already keeps: `out-buffer-offset` is
below `out-buffer-size` on entry, because both flush as soon as it reaches
it.

This also explains why raising `out-buffer-size` from 512 to 4096 helped
less than the reduction in round trips suggested. The number of writes
fell; the cost per byte did not move.

### The rest of it

5.1 us is still about 770 cycles for one `c!` and a compare, so what
remains is the dispatch chain rather than the work: `type`'s loop, the
`task-emit-hook` user variable, the closure call, the local frame. Removing
that needs a way to hand over a buffer in one call, and there are two:

- a block hook in `with-output`, alongside the emit hook; or
- pass the server to URI handler xts, so a handler can call `add-output`
  directly.

The second was prototyped here by changing `serve-page` to call the
handler as `( server -- )`, adding a public `http-type ( addr bytes server
-- )`, and having `serve-file` write each buffer through it. **It showed no
gain beyond the change above.** Measured over six connections in two
captures, the mean gap per chunk went from 33.4 ms to 31.4 ms, against a
spread between connections of about 6 ms. An earlier reading of 50 ms came
from one favourable connection and does not hold up.

So the cheap change is worth making and the interface change is not,
on this evidence. It is recorded here only so the measurement is not
repeated.

## 7. One segment per round trip: found, and not a defect here

Withdrawn as a defect report. The cause was in this fork's USB layer, not
in zeptoIP.

The capture pattern - segment, ack, segment, ack, never several segments
in flight - is a consequence of how long a segment took to reach the
wire, not of the sender waiting for anything. The NCM data endpoints were
single buffered: one packet left per interrupt, and the endpoint had
nothing to offer between a packet completing and software copying the
next one in. A 1514 byte frame in an NTB is 25 packets of 64 bytes, so a
segment cost 25 bus turnarounds. The host's acknowledgement arrived long
before the next segment was ready, which reads as stop-and-wait.

The arithmetic already in this note settles it. Two output buffer sizes
were measured: 4096 gave about 18 segments in 147.5 ms, 2048 about 23 in
186.4 ms. Fitting the time of a send call as a fixed cost plus a cost per
segment gives 9.4 ms a segment and a fixed cost of -2.7 ms, which is zero
within the error of two points. All of it is per segment. 25 packets at
the 0.34 ms a packet measured on the receive side is 8.5 ms, against the
8.2 ms measured.

`send-packet?` was never the constraint, and neither was the window.

Measured since, from the other direction: a transmit test puts 64 byte
packets out at 0.217 ms each, so a full frame is 5.43 ms rather than
8.2 ms. The mechanism holds and is now confirmed twice, but the 8.2 ms
was over attributed to it - it came from a 23 KB page, about 18 segments,
on an older build. The per packet figure is the one to use.

### What is worth reporting

`send-tcp-endpoint` does not return until every byte of the call has been
acknowledged: its loop ends only on `endpoint-send-done?`, which wants
`out-packet-count` at zero and `acked-out-packet-offset` equal to
`out-packet-bytes`. So the most that can be in flight is the length of
one call, and the window drains at every call boundary.

That is a consequence of zero-copy rather than an oversight.
`start-out-packets` keeps the caller's address and the stack transmits
from the caller's buffer, so returning earlier would let a caller
overwrite data a retransmission still needs. It is recorded because the
measurement above shows the call boundary currently costs nothing
measurable next to the per packet cost - there is nothing to act on until
a transmit path is fast enough for it to matter. On this fork it now is:
with both endpoint buffers in use, most of the 8.2 ms should go, at which
point throughput becomes bytes per call divided by a round trip, and
`out-buffer-size` at 512 means one segment per round trip for real.

Two things follow for anyone tuning it:

- `out-buffer-size` in `http_server.fs` bounds in-flight data to one
  call. 512 is a single segment. Larger is better up to the peer's
  window, and the cost is RAM.
- a caller must keep its buffer valid for the whole call, which blocking
  enforces. If that ever becomes non-blocking, either the contract needs
  documenting or the stack needs to copy.

## Not a defect, but easy to fall into

`http_server.fs` requires the interface to be built without the endpoint
process, as its header says and as `pico_w_ipv4_base_no_handler.fs` does
with `init-cyw43-net-no-handler`. Building it with `init-net` instead
starts `<endpoint-process>`, which loops on `get-ready-endpoint` — that
dequeues, so it takes ready endpoints before the server tasks observe
`endpoint-enqueued?`. The connection is accepted, reaches
`TCP_ESTABLISHED` and is never served.

The symptom is indistinguishable from a hung server: `task::dump-tasks`
shows the `http` tasks parked `indefinite`, and a capture shows the
endpoint retransmitting a bare ACK with no data on zeptoIP's refresh
interval. Since nothing then reaches `http-start-set?`, those endpoints
are pinned by the same unbounded wait as defect 2, and the server goes
dead after three attempts.

This was a configuration error here, not a fault in the stack. It is
mentioned only because the failure gives no indication of its cause, and
anything that made the conflict visible — at `start-server`, or from the
endpoint process — would have saved a long afternoon.

# Review of 2026-12-08: scheduling, locking and TCP behaviour on the fast path

A source review of zeptoIP's IPv4/TCP path, prompted by the frame-layer
measurements in MEASUREMENTS.md: the same board moves 495 kB/s each way
simultaneously at the Ethernet frame layer in Forth, and ~275 kB/s one way
through zeptoIP. Items 8 to 16 below are what the review found between
those two numbers, plus the correctness defects met on the way. Line
numbers are from this tree at 062dde38; the zeptoIP sources are unmodified
from upstream. The missing delayed ACK (RFC 1122 §4.2.3.2) is already
recorded in MEASUREMENTS.md and not repeated here.

## 8. Every queue handoff is a polled spin, so its latency is a scheduler round trip

`extra/rp_common/net/buffer_queue.fs`, `put-buffer` (138-158) and
`get-buffer` (161-182).

Both loop on `poll-put-buffer`/`poll-buffer` with `pause-reschedule-last`
between attempts. Nothing wakes the waiter when the queue state changes:
a frame put into an empty receive queue is noticed when the frame process
next comes around the ready queue, and a slot freed in a full transmit
queue likewise. `slock::claim-slock` spins the same way
(`src/common/forth/slock.fs:50-56`). The frame process, the endpoint
process and user tasks all run at the default priority 0
(`frame_process.fs:197` spawns with no priority set;
`endpoint_process.fs:163` defaults to 0), so every handoff on the
receive-process-acknowledge path costs one trip around all ready tasks of
priority 0, on two cores (`frame-process` is pinned to core 1,
`frame_process.fs:197`; the frame device's task is typically on core 0).

Measured consequence on this fork: handoff and queue stages of 0.10 and
0.65 ms per frame, and an empty measurement window of 0.077-0.119 ms,
against ~0.05 ms of bus time for a 64-byte packet. Any compute-bound task
at priority 0 adds its whole slice to every handoff.

Recommendation: give each buffer queue a semaphore (give on put when it
was empty, on retire when it was full; take instead of the poll loop), or
at least document that the stack's tasks should be raised above priority 0.
Either removes the dependence of per-frame latency on unrelated tasks.

## 9. The endpoint lock is held across segment construction, checksum and an unbounded wait for transmit queue space

`extra/rp_common/net/net_ipv4.fs`, `send-tcp-endpoint` (4451-4519) and
`send-data-ack` (4524-4554); `construct-and-send-frame` (3761-3784).

The quotation `send-tcp-endpoint` runs under `with-endpoint` (4470-4505)
calls `send-data-ack` (4488), so the segment goes out while the endpoint
lock is held. That call,
still under the lock, takes `outgoing-buf-lock` (3782), moves the payload
into the shared `outgoing-buf`, computes the TCP checksum over it in
software (4540-4544), and calls `put-tx-frame` (3774) — which, with the
transmit queue full, is `put-buffer`'s poll loop under
`task::no-timeout` (3762): an unbounded wait holding both locks.

Incoming ACK processing takes the same endpoint lock
(`process-ipv4-ack-packet`, 3184-3221), so the frame process stalls on
the sender for the whole construction, and behind the transmit queue when
it is full. With one `outgoing-buf` per interface (all senders serialize
on `outgoing-buf-lock`, 3782), transmit backpressure propagates into
receive processing: the per-segment ACK for received data is also sent
under the endpoint lock from the frame process itself
(`process-ipv4-basic-ack`, 3263-3274), through the same shared buffer and
the same queue. This couples the two directions, which bears directly on
the frame layer running full duplex while zeptoIP has only been measured
one way. `retire-rx-data`'s buffer compaction `move` (893-899, up to the
whole 6000-byte in-buffer) also runs under the endpoint lock.

Recommendation: drop the endpoint lock before constructing and enqueueing
a segment (snapshot seq/ack/window under the lock, build and send
outside it), and bound or fail the transmit-queue wait rather than
holding locks across it.

## 10. The frame process refreshes every endpoint after every frame, and an idle established connection emits a bare ACK every 800 ms forever

`extra/rp_common/net/frame_process.fs` 182-183;
`extra/rp_common/net/net_ipv4.fs`, `refresh-interface` (5171-5224),
`endpoint-refresh-ready?` (1993-2021), `next-endpoint-refresh-timeout@`
(2041-2088), `escalate-endpoint-refresh` (2090-2128).

`run-frame-process` calls `process-refresh` after every received frame,
not only on the `refresh-interval` timeout. Each call walks DHCP state,
the time-wait list, and all `max-endpoints` endpoints, taking each
endpoint's lock and computing `init * multiplier^refreshes` in S31.32
fixed point (`s>f fi** f*`, 2050-2052) per endpoint — per frame. This is
pure per-frame overhead in the hot path, and it contends the endpoint
locks against user tasks.

Separately, for an endpoint in TCP_ESTABLISHED or TCP_CLOSE_WAIT with no
traffic, the refresh fires at 100 ms, escalates 200, 400, then clamps at
`established-max-refreshes` (3): a bare ACK every 800 ms, forever, per
idle connection (5181-5198; config 144-151). The code that suppressed
this when nothing was missing (`established-no-missing-refresh-timeout`,
5000) is commented out (2046-2063, 2095-2100). RFC 1122 §4.2.3.6 has
keep-alives off by default with a two-hour floor. Over a USB NCM link
each ACK is its own NTB and USB transfer and wakes the host; it is the
same cost pattern as the time-wait ACKs of item 4, but permanent.

Recommendation: run `process-refresh` only on the timeout branch (the
frame branch already has fresh input to react to), and make the
established-state refresh conditional on outstanding or missing data —
reinstating the no-missing timeout path would do.

## 11. Loss recovery is a fixed 150 ms go-back-N timeout, and every arriving ACK restarts it

`extra/rp_common/net/net_ipv4.fs`, `send-tcp-endpoint` (4474-4484),
`start-endpoint-timeout` (1593-1598), `increase-endpoint-timeout`
(1600-1607), `resend-packets` (307-315), `ack-packets` (175-207);
`net_config.fs` 97-106.

There is no RTT estimate: the retransmit timeout is `init-timeout`
(1500 ticks, 150 ms), doubling once (`max-retransmits` is 1, so the
backoff exponent clamps at 2^1 = 300 ms) however many retransmissions
occur. On expiry `resend-packets` rewinds to the acked offset: the whole
outstanding window is resent. There is no fast retransmit: a duplicate
ACK is discarded without count (`ack-packets` exits at 179 when the ack
precedes `first-out-packet-seq`), and `process-ipv4-ack-packet` calls
`start-endpoint-timeout` on every ACK it accepts (3220) — including ones
that acknowledge nothing new — so duplicate ACKs push the retransmit
timer out rather than advancing recovery, and also zero
`endpoint-retransmits`, defeating the backoff.

On this link the RTT is ~2 ms, so one lost frame (e.g. a receive-queue
drop under load) costs at least 75 round trips of stall plus a full
window of retransmission. Recommendation: retransmit on the third
duplicate ACK; restart the timer only when the ack number advances; and
derive the timeout from a measured RTT (RFC 6298) or at least make
`init-timeout` proportionate to link speed.

## 12. Draining the receive buffer never announces the reopened window

`extra/rp_common/net/net_ipv4.fs`, `retire-rx-data` (1743-1749),
`endpoint-done` (4194-4203), `in-packets-window@` (515-526).

The advertised window is the free space in the endpoint's in-buffer at
the moment an ACK happens to be sent — on data arrival (3263-3274) or on
the refresh timer. When the reading task consumes data (`endpoint-done`
-> `retire-rx-data` -> `clear-in-packets`), the window reopens silently:
no ACK carries the new window until the peer sends another segment, which
it can only size against the old, smaller window, or until the 100-800 ms
refresh ACK. The sequence under load is: each arriving segment is ACKed
with a window shrunk by everything not yet read; the reader then drains
the whole buffer and tells nobody. The peer's usable window is therefore
always one reader-wakeup stale, which caps in-flight data below the
configured window and is consistent with doubling
`max-endpoint-in-size` measuring +23% rather than +100%, with the
effective round trip growing with the window (13.8 ms at 3000, 22.4 ms at
6000, MEASUREMENTS.md). If the window ever closes fully, reopening waits
on the refresh timer or a peer probe. RFC 1122 §4.2.3.3 expects a window
update when the window opens by a maximum segment or half the buffer.

Recommendation: from `endpoint-done`/`retire-rx-data`, when the window
has grown by at least one MSS (or half the buffer) since last advertised,
send a bare ACK with the current window.

## 13. A RST is honoured with no sequence validation

`extra/rp_common/net/net_ipv4.fs`, `process-ipv4-rst-packet` (3437-3453).

Any segment with RST (or RST+ACK) whose four-tuple matches a connection
moves it to TCP_CLOSED outright; the sequence number is never compared to
the receive window. RFC 9293 §3.5.3 / RFC 5961 §3 require a RST to be
in-window (ideally exactly RCV.NXT) before it is acted on. As it stands
a blind third party that guesses the four-tuple kills the connection, and
— locally relevant — the peer RSTs that zeptoIP's own time-wait ACKs
provoke (item 4) carry sequence numbers from a dead connection: if the
four-tuple is reused within the 2.5 s time-wait lifetime, such a stale
RST tears down the new connection.

Recommendation: drop a RST whose sequence number is outside the receive
window; RFC 5961's challenge ACK for in-window-but-not-exact is optional.

## 14. A retransmitted SYN changes its source port and sequence number

`extra/rp_common/net/net_ipv4.fs`, `refresh-interface` TCP_SYN_SENT arm
(5200-5212), `reset-endpoint-local-port` (1734-1741).

When the SYN_SENT refresh fires (1 s, doubling), the endpoint picks a new
ephemeral local port and a new initial sequence number, then sends what
is in effect a different connection attempt. A SYN-ACK to the earlier
SYN, delayed past one refresh, matches nothing (the port is gone) and is
answered with a RST, so a handshake whose first SYN or SYN-ACK is merely
slow — not lost — can never complete; it only succeeds when a full
exchange fits inside one refresh interval. RFC 9293 retransmits the same
SYN from the same port with the same ISS.

Recommendation: retransmit the SYN unchanged; reset the port only when
the attempt is abandoned.

## 15. Received TCP segments are not checksum-verified

`extra/rp_common/net/net_ipv4.fs`, `process-ipv4-tcp-packet`
(2938-2960).

Dispatch goes straight from the flags; `compute-tcp-checksum` is called
only on the send paths (3104, 3135, 4544). A corrupted segment that
survives the link CRC is accepted into the stream. RFC 9293 §3.10.7
requires validation. The cost on this class of hardware is real (~70 us
per full segment, in the frame process), which may be the reason; if it
stays omitted it should at least be a documented, deliberate choice, or a
config flag.

## 16. The window gates whether a packet may be sent but not its size

`extra/rp_common/net/net_ipv4.fs`, `send-packet?` (296-305),
`next-packet-size@` (255-265).

`send-packet?` admits a new packet while in-flight < window;
`next-packet-size@` then sizes it against the whole window rather than
`window - in-flight`. With window 6000 and 5900 in flight, a further
full-MSS segment goes out, 1360 bytes past the advertised window (and
`small-send-bytes max` can push 16 bytes into a window of 1-15). RFC 9293
§3.8: a sender must not send beyond the window; a strict peer discards
the excess, which then waits out item 11's timeout. Recommendation: cap
the segment at `out-packet-window @ ` minus the unacknowledged span.

## Reviewed, nothing significant found

- Interrupt level: zeptoIP runs nothing at interrupt level and never
  masks interrupts; slocks spin-yield rather than disable (slock.fs
  50-56). Lock hold times are the issue (item 9), not masking.
- Timer handling: all timeouts compare `systick-counter` differences in
  0.1 ms ticks; no wraparound or granularity errors found. The constants,
  not the mechanism, are the problem (items 10, 11).
- Multicore: the receive queue is single-producer/single-consumer under
  separate slocks with offsets published after data (buffer_queue.fs
  92-135); locks and semaphores are SMP-safe. No data race found. The
  core-1 pinning of `frame-process` (frame_process.fs:197) is a latency
  point only in combination with item 8's polling.
- `ack-packets`, `add-in-tcp-packet` and the out-of-order insertion logic
  were read against sequence wraparound; comparisons are consistently
  difference-based and wrap-safe.

## 17. A word in the saved mini-dictionary image cannot be shadowed across a reboot

`src/common/forth/minidict.fs`, `init-flash-mini-dict` (280-301),
`add-flash-mini-dict-start` / `add-flash-mini-dict-end`,
`find-optimized-wid` (381-391); `src/common/forth/save_minidict.fs`.

On a build whose setup ends with `mini-dict::save-flash-mini-dict`,
compile to flash a constant whose name the build already defines, commit,
and reboot: the new definition wins every lookup until the reboot and
none after it.  The console itself then resolves the old word, so the
shadow is not merely missed by one caller; it is invisible.

Reproduction, on such a build, where the setup defined
`true constant usb-ncm?` before the save:

    compile-to-flash
    false constant usb-ncm?
    commit-flash
    usb-ncm? .    \ 0 - the shadow wins
    reboot
    usb-ncm? .    \ -1 - the saved entry answers again

The control shows reconstruction handles post-save words: define
`: flagtest ." old" ;`, commit, shadow it with `: flagtest ." new" ;`,
commit, reboot - `flagtest` still prints `new`.  Only a name already
inside the saved image reverts.

Mechanism, from the two adders: on a same-name match,
`add-flash-mini-dict-end` (the live path, via the finalize hook) stores
over the matching slot, which is why a shadow works within the session;
`add-flash-mini-dict-start` (the boot reconstruction path) returns
without storing, so the flagged newer word is never admitted and the
image's entry answers every lookup, `find-optimized` having no
linear-flash fallback.  The skip is not unconditionally wrong: the
reconstruction walk runs newest first, so against an entry this walk
placed, skipping correctly keeps the newer word, and shadowing a
post-save word across a reboot works today for exactly that reason.  It
is wrong only against entries the saved image placed, which are older
than every flagged word.

Recommendation: re-admit the flagged words oldest first through the
replacing adder (or equivalently, make the insertion keep whichever of
the two words is newer in the dictionary chain).  Each newer word then
replaces, and the newest wins against image entries and within the walk
alike.  Replacing on every match in the current newest-first walk would
instead let an older flagged word overwrite a newer one, breaking the
case that works today.

## 18. Small volumes get FAT16 or FAT12 from host formatters

`src/common/forth/fat32.fs` mounts FAT32 alone, correctly refusing other
widths at the version field check (1182). Every Linux formatter picks
FAT16 below about half a gigabyte and FAT12 below a few megabytes, which
is every zeptoforth flash block store, so a user who formats the mass
storage drive with host defaults gets a filesystem the board then cannot
mount. Worked around here by formatting from the board instead
(extra/common/init_fat32.fs, wrapped for the file server), which also
removes the host's tools from the geometry entirely. FAT16 support would
mostly be contained behind the existing fat@/fat! methods plus a special
case for the fixed root directory region; FAT12 adds packed entries
straddling sector boundaries. Noted as an observation rather than a
request: the board-side formatter is the better answer for board-owned
media, and external media are where width support would earn its keep.

## 19. claim-lock's timeout path corrupts lock ownership

`src/common/forth/lock.fs`, `claim-lock`, the `check-timeout` branch a
waiter runs when its `with-timeout` deadline passes while it is blocked.
Both of its arms are wrong, and each ends in a `release-lock` failing
`x-not-currently-owned` while the lock's bookkeeping is damaged:

- Still queued (the lock was never granted): the code runs
  `current-task lock next-lock-hold` before raising `x-timed-out`, which
  writes the timing-out waiter into `lock-holder-task` while another task
  genuinely holds the lock, and registers the lock on the waiter's
  held-locks chain. The real holder's eventual `release-lock` then fails
  the ownership check. The embedded `restore-priority` also walks the
  waiter's held-locks chain for a lock that was never on it.

- Already granted (release-lock handed this task the lock in the same
  window the timeout expired): the code gives the lock away to the next
  waiter and returns normally. The caller proceeds into its critical
  section unlocked — mutual exclusion is broken outright, with whatever
  concurrent-mutation damage the section was guarding against — and its
  own `release-lock` then fails the ownership check.

Neither arm needs the lock to be contended in any unusual way: any claim
that times out takes the first arm, and any grant that races a timeout
takes the second. Under a workload where hold times approach waiters'
timeouts (see item 9, which holds the endpoint lock across queue waits)
this fires routinely. Observed here as repeatable crashes of the zeptoIP
send path under concurrent HTTP load: a panic with the
`x-not-currently-owned` message out of `with-timeout`/`with-lock`/
`claim-lock` frames, and, before the mechanism was found, an unexplained
scheduler hard fault consistent with the unlocked critical section.

The fix applied here: the still-queued arm removes the wait, restores
only the waiter's own priority (undoing `set-wait-priority`'s boost,
recomputed from its held-locks chain where it has one), restores
`ram-here`, and raises; the already-granted arm keeps the lock and
returns success, since `release-lock` has already registered the hold
completely and consistently — a blocking word inside the critical
section still observes the expired timeout, so the deadline is not
silently extended. An alternative for the second arm is to hand the lock
on and raise `x-timed-out`; what matters is that it must not both
forfeit the lock and report success.

Checked against upstream master 3feca158 (2026-12-08): both arms are
present, `lock.fs` lines 282 to 297.

Re-read on 2026-12-11 against upstream at 3feca158; the analysis stands,
with two refinements.

The still-queued arm is the ordinary case: every claim that times out
takes it. It also does more than overwrite the holder. `next-lock-hold`
begins with `current-task lock restore-priority`, which searches the
task's held-locks chain for a lock that is not on it. With other locks
held the search ends harmlessly; with none, `current-lock` is 0 and the
loop reads `0 lock-prev-held @`, address 8, and follows whatever it
finds.

The already-granted arm is narrow. `do-ready` sets the task's state to
`readied`, which clears a timed-out mark, so the arm is reached only when
the scheduler on the waiter's core reads `blocked-timeout`, the grant
arrives from the other core, and the scheduler then writes
`block-timed-out` over it. It needs two cores and has not been provoked.

`test/common/lock_timeout_test.fs` demonstrates the first arm on one
board, with the kernel's `claim-lock` and a verbatim copy of upstream's
side by side: after a waiter's claim times out, `lock-holder-task` names
the waiter and the holder's `release-lock` raises
`x-not-currently-owned`; under load a task enters the critical section
while another is inside.

## 20. IPv4 TCP: four data stack imbalances in the frame-process path

All four are in `extra/rp_common/net/net_ipv4.fs` on upstream master and
run on the frame-process task, whose data stack is 256 bytes
(`frame_process.fs`, `1024 256 1536 1 spawn-on-core`). The depth that
accumulates there is never recovered: the task's loop restarts each pass
from wherever the last one left the stack. A task's data stack sits
directly above its task structure, so once it fills, the next push
overwrites the structure from its end guard downwards and `switch-tasks`
calls `handle-panic`.

- `time-wait!` (line 2187): `true self time-wait-active?` has no `!`. It
  leaves two cells, the flag and the field address, each time a
  connection is entered into the time-wait list, and the record is never
  marked active, so `match-time-wait` can never match. `net_ipv6.fs` line
  2282 has the store.

- `process-ipv4-syn-packet` (line 2996): passes
  `src-addr addr bytes endpoint self`, five cells, to `send-ipv4-syn-ack`,
  which takes `{ src-addr dest-addr addr bytes endpoint self }`, six. One
  cell below is consumed for each accepted SYN. `net_ipv6.fs` passes both
  addresses.

- `process-ipv4-ack-packet` (line 3212): the default branch of the state
  `case` is `drop 2drop 2drop`, which drops the selector itself, and
  `endcase` then drops one further cell. The FIN+ACK dispatcher's default
  is `>r 2drop 2drop r>`, which is balanced. `net_ipv6.fs` line 3849 has
  the same `drop 2drop 2drop`.

- `process-ipv4-syn-packet` again (line 2999): when
  `find-listen-ipv4-endpoint` finds nothing it returns `0 false`, and the
  `else` branch sends the RST without dropping the `0`. One cell is left
  for every SYN that arrives with no endpoint listening. `net_ipv6.fs`
  line 3553 drops it. A browser reaches this within one page load: it
  opens more connections at once than a small server has listening
  endpoints, so the surplus SYNs are refused.

Measured with a depth probe in the frame-process loop while an HTTP
server on the board answered one request per connection: two frames per
connection changed the depth, the accepted SYN and the closing FIN+ACK,
for a net gain of one cell per connection, and no change while idle. With
the 256-byte stack the board panicked after a few page loads; with a
1024-byte stack, after roughly one recursive fetch of a documentation
tree. Each panic was `handle-panic` from the guard check in
`switch-tasks`, in PendSV, with the frame-process task current.

228 to 232 bytes of the 256 were in use at the moment of two of the
panics. That figure includes the cells already leaked, so it does not
show what the receive, refresh and send paths need on a balanced stack;
that has not been measured.

Checked against upstream master 3feca158 (2026-12-08): all four are
present at the lines given, and the stack is still 256 bytes
(`frame_process.fs` line 197). The ACK dispatcher's default branch needs
the endpoint to leave the seven states the `case` handles between
`find-connect-ipv4-endpoint` and the state read, `match-ipv4-connect?`
having excluded `TCP_CLOSED` and `TCP_LISTEN`; the other three are on
ordinary paths.

3feca158 itself fixes a fifth imbalance in the same file, which this
branch still has because it is merged only through c09176d3:
`add-in-tcp-packet` (line 624), where `diff current-diff <` was followed
by `diff bytes + current-diff <= if` with no `and`, leaving one flag for
each pass of the loop when a segment arrives while out-of-order segments
are held. `net_ipv6.fs` line 627 likewise.

### Further imbalances, found by inspection

Found on 2026-12-10 by tracing each branch in the source. None has been
exercised on hardware. All are present in upstream master 3feca158 and
the line numbers are upstream's. `+n` is cells left behind, `-n` cells
consumed from below.

Frame-process task, `net_ipv4.fs`:

- `process-ipv4-packet` (2934): the default branch,
  `>r 2drop 2drop drop r>`, drops five of the six operands. +1 for each
  accepted packet whose protocol is not ICMP, TCP or UDP.
- `process-fragment` (2924): `fragment-collect clear-fragment` lacks
  `self`. -1, and `clear-fragment` dispatched on whatever cell lay below,
  for each datagram reassembled.
- `apply-fragment` (2261): `dup bytes <> if false exit then` exits with
  the total length still on the stack. +1 for a fragment whose total
  length exceeds the bytes received.
- `process-ipv4-mdns-request` (3622): `with-allot not if exit then` exits
  with the name flag still on the stack. +1 for each mDNS query whose
  name does not parse, with mDNS enabled.
- `process-ipv4-dhcpack` (4990): a single `drop` after
  `find-var-dhcp-opt` fails, which returns `0 0 false`. +1 for each
  DHCPACK carrying no DNS server option.

Frame-process task, `net_misc.fs`, shared by IPv4 and IPv6:

- `tcp-mss@` (1052, 1054, 1055): the three `0 false exit` in the default
  branch of the `case` leave the selector. +1 for each SYN or SYN+ACK
  carrying an option other than END, NOP or MSS that is truncated or has
  a length below 2.
- `find-fixed-dhcp-opt` (1115 to 1139) and `find-var-dhcp-opt` (1148 to
  1172): `bytes 0> if ... then` has no `else`, so when the options run
  out without DHCP_END `until` takes its flag from below. The truncated
  option test (1126, 1159) pushes its result and carries on: +3 and +4
  where that option is the one sought.

Frame-process task, `net_ipv6.fs`:

- `process-icmpv6-router-advertise-packet` (4699): `dup 0= if exit then`
  leaves the zero. +1 for each router advertisement with a zero lifetime
  during router discovery.
- `process-ipv6-mdns-request` (4297): as IPv4.
- `ipv6-multicast-addr-listen?` (3385) and `ipv6-addr-listen?` (3428): a
  stray `and` after `ipv6=` in the deprecated address loops. -1 for each
  pass, and the result depends on the cell below; only while an address
  is deprecated.
- `refresh-valid` (6418): `false intf-dhcpv6-set? !` lacks `self`. -1 and
  a store to a low address on every refresh once a DHCPv6 address's valid
  time has passed.

Other tasks:

- `<ipv4-interface>` and `<ipv6-interface>` constructors (`net_ipv4.fs`
  2782, `net_ipv6.fs` 2955): `lock-size self mdns-hostname-lock
  init-lock`, where `init-lock` takes the address only. +1 once, on the
  task that creates the interface.
- `resolve-dns-ipv4-addr` (3890) and `resolve-dns-ipv6-addr` (4892): a
  cached entry with a non-zero response falls into the loop with its
  address still on the stack. +1 and +4.
- `allocate-dns-name-heap` (`net_ipv4.fs` 1174, `net_ipv6.fs` 1184):
  `2drop 0 false 0` after a `try` with two operands. +1, and
  `save-dns-name` (1157, 1167) does not drop the returned zero: +1 more
  for each failed allocation.
- `age-out-mac-addrs` (`net_ipv6.fs` 1252): `2@ -1. <> if` compares the
  two halves of the constant with each other. +2 for each pass, 32 a
  call, and the ageing never runs.
- `attempt-ipv4-dhcp-arp` (`net_ipv4.fs` 3874): the timeout is stored and
  then `self swap` reaches below the word's own cells. -1 for each wait.
  The word has no caller.
- `parse-byte` (`http_server.fs` 206): `not if addr bytes + 0 0 false
  false exit then` leaves the value `parse-unsigned` returned. +1 on the
  HTTP task for each URI matcher that reaches an invalid percent escape.
- `serve-dir` (`http_server_files.fs` 152 to 158): the redirect branch
  exits without dropping `dir`. +1 on the HTTP task for each request
  naming a directory without its trailing slash.
- `prepare-faulted-state` (`src/common/forth/exception.fs` 60 and 66,
  from b704e661, which is not merged here): `flush-console-hook @
  saved-flush-console-hook` and the error hook's equivalent lack `!`. +4
  for each fault, and `restore-hooks` then loads two variables that were
  never written.

## 21. http_server.fs: an exception while handling a request ends the task

`extra/rp_common/net_tools/http_server.fs`, `http-main`. Each HTTP task is
spawned directly on `http-main`, and inside its loop only
`wait-ready-endpoint` runs under `try`. `recv-data` and `handle-input`
follow it unprotected, while the task's timeout is still the request's
deadline (`close-delay` from the request's start). An exception raised
there, such as `x-timed-out` from a wait on a connection the far end has
abandoned, leaves the loop and ends the task. Nothing restarts it, so
each such connection removes one server task for good; with three tasks,
three abandoned connections leave the port answering every SYN with RST.

Observed with a browser: refreshing a page a few times while it was
loading left one of three HTTP tasks in `dump-tasks`, and every later
connection was refused. One request per connection from `curl` did not
provoke it.

Changed here so that an exception from handling a request closes that
connection and returns the task to listening, with a count and the
latest exception kept for `net-http-diag::http-abandoned.`
(`extra/rp_common/diagnostics/http_diag.fs`).

In the same loop, the recovery after a timed-out `wait-ready-endpoint`
called `['] close-tcp-endpoint try` with two operands and, when that also
timed out, removed the exception and one operand with `2drop 0`, leaving
one cell on the task's data stack each time. **Fixed upstream in
91270a04** (2026-12-08), which makes it `2drop drop 0` here and in
`tcp_client.fs` and `tcp_server.fs`. This branch has the same change in
`http_server.fs` but not yet in the other two files, being merged only
through c09176d3.

Checked against upstream master 3feca158 (2026-12-08): `recv-data` and
`handle-input` are still outside any `try`, `http_server.fs` lines 650
and 651. Upstream's `max-endpoints` is 4, so the three tasks above are
its default; here it is 8 and the server has seven.

## 22. exception.fs: two saved hooks are never stored

`src/common/forth/exception.fs`, `prepare-faulted-state`, added in
b704e661. Lines 60 and 66 read

```
flush-console-hook @ saved-flush-console-hook
error-flush-console-hook @ saved-error-flush-console-hook
```

with no `!`. Each fault leaves four cells on the stack, and
`restore-hooks` then loads the two flush hooks from variables that were
never written. The neighbouring lines all end in `!`. Found by
inspection; not exercised.

## 23. net_ipv6.fs: unterminated string in a debug block

`extra/rp_common/net/net_ipv6.fs`, upstream line 6064, inside
`[ debug? ] [if]`:

```
cr ." Non-matching DHCP transact ID's
```

has no closing quote, so with `debug?` true the string runs on to the
next `"` and the definition does not compile as written. Harmless while
`debug?` is false.

## 24. block.fs: an unwritten block costs a search of every sector, inside a critical section

A block is found by reading sector headers until its id turns up
(`find-block`), with the four most recently used sectors tried first. A
block that was never written is therefore known to be missing only after
every sector has been read, and the whole search runs between
`begin-critical` and `end-critical`.

### Measured

RP2350 at 150 MHz, 224 sectors, a 14 MB FAT32 volume over `<blocks>`
holding the html documentation:

| | |
| --- | --- |
| Lookup of a block in a remembered sector | 9 us |
| Lookup of a block that does not exist | 7.6 ms |
| Blocks unwritten among the first 512 of the volume | 293 |
| A host reading the volume over USB mass storage, per 512 byte sector | 6.2 ms fetching, 0.6 ms sending |

A filesystem reads unwritten blocks all the time: free space, and
whatever of its tables formatting left alone. Each one held off every
other task on the core for 7.6 ms.

### What was done here

One bit per block id below `block-count`, built at `init-block`, set
before a block is written and cleared after it is deleted; 1764 bytes of
RAM with 224 sectors. An unwritten block is answered without a search.
The fetch fell to 0.38 ms a sector and the read rate rose from 58 kB/s to
314 kB/s. Staging commit 227f86ee.

Lookups of blocks that exist but are in none of the four remembered
sectors still search everything; a wait of 7.9 ms was seen after the
change. A full index, two bytes a block, would remove those at about
28 KB of RAM here.

### Also in block.fs

- `delete-block` leaves a cell on the data stack: `qspi-base block-size +`
  is pushed ahead of `old-flag!`, which takes two. `delete-blocks` and
  `copy-block` inherit it. Removed in the same commit.
- The public `block!` is commented `( addr id -- success )` and returns
  nothing.

## 25. lock.fs: the timeout path still calls restore-priority for a lock never held

86f3dca5 removes the call to `next-lock-hold` from the still-queued arm of
`claim-lock`'s timeout path, which ends the corruption of ownership. The
arm still calls `current-task lock restore-priority`, and
`restore-priority` assumes the lock is on the task's chain of held locks.

- With another lock held, the walk reaches the end of the chain without
  finding it and returns; the priority raised for the wait is left as it
  is.
- With no lock held, `current-lock-held` is 0 and the walk begins at
  `0 lock-prev-held @`, address 8, and follows whatever it reads.

`test/common/lock_timeout_test.fs` in the staging repository has the
case: `' lock::claim-lock lock-timeout-test::run-case-bare`. Not run.

## 26. http_server.fs: reporting an abandoned request can block the task

e53c21be reports the exception with `display-red`, the exception's own
message and a bell, through `with-error-console`, before it closes the
endpoint.

- An abandoned browser connection raises `x-timed-out` routinely, so the
  console shows "timed out" under ordinary load.
- On a build whose console is USB CDC, `usb-emit` waits for a terminal to
  be open. With none attached, a server task that catches an exception
  stops there with its endpoint unclosed, and each further abandoned
  connection takes another task. By reading; not reproduced.

## 27. Defects found by a static stack check of the whole tree

A checker that follows the data stack through every definition from the
stack comments was run over `src/`, `extra/` and `test/` at fc6e0cc1. The
tool, its output and a report are in the private repository
`zeptoforth-stack-check`, branch `1_stack_check`. Those below were
confirmed by reading and are not covered by earlier items.

| Where | Word | What is wrong |
| --- | --- | --- |
| `src/rp_common/forth/clocks.fs:39-41` | `x-bad-refclk`, `x-bad-vcofreq`, `x-bad-sysclk` | A stray `,` after the string: displaying the exception takes a cell off the stack and compiles it at `here`. |
| `src/rp2040/forth/pwm.fs:206`, `src/rp2350/forth/pwm.fs:270` | `retard-pwm-phase` | `begin index CH_CSR_PH_RET@ = until`: `=` has one operand of its own and consumes a cell of the caller's each pass. |
| `src/rp2040/forth/timer.fs:102`, `src/rp2350/forth/timer.fs:108`, `src/rp2350/forth/timer1.fs:107` | `us-counter` | A retry after the low word wraps leaves the rejected reading's two cells under the result. |
| `src/rp_common/forth/i2c.fs:1508` | `clear-i2c` | `dup i2c-addr @` inside `?dup if` takes the status value for the I2C structure. Balanced; the abort is not cleared. |
| `src/stm32f407/forth/spi.fs:580`, `stm32f411:684`, `stm32f746:637`, `stm32l476:592` | `buffer>spi` | `port h!` where the 8 bit arm has `port c@`: writes a stray cell to the data register, -2 on the stack. |
| `src/common/forth/float32.fs:189` | `parse-exponent` | `2drop` after `addr bytes validate-exponent not if`, with `addr` and `bytes` locals: removes two cells of the caller's on an invalid exponent. |
| `src/common/forth/int_overload.fs:162-166` | `register-int-overload` | Leaves the adapter on the stack for every overload after the first. |
| `src/common/forth/action.fs:177-179` | `advance-action` | Leaves the action when it is not the schedule's next. |
| `extra/rp_common/cyw43/cyw43_bus.fs:260` | `>cyw43-wlan` | `cyw43-wlan-tx-buf to buffer` lacks `self`. |
| `extra/rp_common/net_tools/pico_w_repl_ipv4.fs:225`, `pico_w_repl_ipv6.fs:225` | `do-rx-data` | Leaves `c-addr bytes` for an empty packet. |
| `extra/common/base64.fs:96`, `:105`, `:113` | `decode-3`, `decode-2`, `decode-1` | `drop` after a failed `parse-base64`, which left only `false`. |

The report also lists stack comments that contradict their code, among
them the method declarations of `init-tcp-stream`,
`close-tcp-established` and `send-fin-reply` in `net_ipv4.fs` and of
`with-fat32-lock` in `fat32.fs`, which omit arguments. About 290 further
reports have not been read.

## 28. minidict.fs: flash-mini-dict-free is wrong after a boot from a saved mini-dictionary

`compute-flash-mini-dict-free` starts from the entry count less one and
subtracts one for each entry whose first cell is zero. Those are the
empty entries, so after a boot that loads the saved image the variable
holds the number of entries in use, less one, and not the number free.

The loop tests the hash cell with `0 r3 cmp_,#_  ne bc>  1 r2 subs_,#_`,
which skips the subtraction for an occupied entry. The words that add an
entry test the word cell, at offset 4, and treat zero as empty.

Observed on an `rp2040_big` (7680 entries) with the class-based USB
stack, zeptoIP and the HTTP file server loaded, after a reboot:
`mini-dict::flash-mini-dict-free @ .` prints 7406. Counting the entries
whose word cell is not zero gives 7407 in use, so 273 are free:

    : used-entries ( -- n )
      0 internal::flash-mini-dict dup internal::flash-mini-dict-size + swap
      ?do i cell+ @ 0<> if 1+ then 8 +loop
    ;

Effect: `register-flash-mini-dict-space` tests this variable, so after a
reboot `x-flash-mini-dict-out-of-space` is not raised when the table
fills, and the add words then probe a full table without finding a free
entry. By reading; a full table after a reboot was not reproduced. On a
first load the table is cleared and counted down correctly, and the
exception is raised: an `rp2040` (6144 entries) reported it part way
through `usb_class_ncm.fs`.

Suggested: test the word cell and subtract when it is not zero.

### Entries the class-based USB stack needs

It defines about 420 more words than `usb_core_and_cdc.fs` and `usb.fs`
(about 650 against 230). Estimated entries in use after the setup file,
by counting definitions and calibrating on the `rp2040` failure:

| Setup file | Entries | `rp2040` (6144) | `rp2040_big` (7680) |
| --- | --- | --- | --- |
| `setup_full_usb.fs` | 5830 | about 310 free | about 1850 free |
| `setup_full_usb_device.fs` | 6250 | does not fit | about 1430 free |

`usb_ncm_files_ipv4_all.fs` adds about 1170, which agrees with the 7407
counted above.
