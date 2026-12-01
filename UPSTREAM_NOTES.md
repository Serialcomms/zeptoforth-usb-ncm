# Notes for upstream

Two defects in zeptoIP and one in `net_tools/http_server.fs`, found while
bringing a new `<frame-interface>` (USB CDC-NCM) up against the existing
stack on an RP2350. All three are independent of the frame device and
should reproduce on a Pico W.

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
the flags are right but the sequence number should come from
`tcp-ack-no` rather than `prandom`; a random sequence number will fail the
peer's in-window check under RFC 5961.

Both branches need the incoming flags, which are available as
`addr tcp-flags c@` before `addr` is consumed by `tcp-seq-no @ rev`.

## 2. An endpoint left in TCP_ESTABLISHED is never recovered

`extra/rp_common/net_tools/http_server.fs`, `http-main` and
`init-http-state`.

`http-main` sets the wait timeout from `http-start-set?`:

```forth
            self http-start-set? @ if
              self http-start @ close-delay + systick-counter - 0 max timeout !
            else
              no-timeout timeout !
            then
```

`init-http-state` clears `http-start-set?`, and it is only set once data
has arrived. So between a completed handshake and the first byte of a
request the wait is unbounded. A connection that establishes and then goes
quiet — a peer that abandons it, or a lost request segment — pins its
endpoint in `TCP_ESTABLISHED` permanently, with the server task parked in
`wait-ready-endpoint`.

`net-config::max-endpoints` is 4 and `http-server-count` is
`max-endpoints 1- 1 max`, so three such connections exhaust the pool. From
then on every SYN falls through to `send-ipv4-rst-for-packet`, and with
defect 1 above the port appears to have stopped responding. Recovery needs
a reboot.

The timed-out branch in `http-main` already does the right thing — it
closes the endpoint and calls `init-http-state`, which re-listens — so a
bounded wait for the pre-request case looks sufficient, whether that is
`close-delay` or a separate establishment timeout.

Observed signature, with no client connected: the endpoint retransmitting
a bare ACK every 811 ms, carrying no data, while `task::dump-tasks` shows
the `http` tasks `indefinite`.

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
endpoint — would make an exhausted pool visible at the point it happens
rather than as unexplained resets later.
