# Notes for upstream

Three defects found while bringing a new `<frame-interface>` (USB CDC-NCM)
up against the existing stack on an RP2350. All are independent of the
frame device and should reproduce on a Pico W.

Nothing here is changed in this fork; the files are as upstream.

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
