# Notes for upstream

Defects found while bringing a new `<frame-interface>` (USB CDC-NCM) up
against the existing stack on an RP2350. All are independent of the frame
device and should reproduce on a Pico W.

Items 1 to 3 were reported first and **were addressed upstream in 787b11f6,
two of them completely**, for IPv6 as well as IPv4. What each of those
items says below is the state before that commit, kept as the record of
what was reported; the resolution is noted at the end of each.

Item 4 was found afterwards, while measuring HTTP throughput over the NCM
link, and is present in the current tree. It concerns TIME-WAIT rather than
the connection paths the earlier items cover.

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
