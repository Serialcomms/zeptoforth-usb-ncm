# Overnight sweep, 2026-12-10

| | |
| --- | --- |
| Start | 2026-12-10 01:00:30 GMT |
| End | 2026-12-10 01:53:43 GMT |
| Elapsed | 0 h 53 min |

Branch `usb-core-updates`, starting at 007c9bb. Upstream master fetched
read-only at 3feca158 (2026-12-08, "Fixed bugs that were leaving garbage on
the stack").

Everything below is from reading source. Nothing was run. Line numbers
are this branch's working tree unless marked *upstream*; for
`net_ipv4.fs` the two agree up to line 3304 and this branch is 6 higher
after it.

## Readings taken where the brief left a choice

- The session had no `add_repo` tool. The repository was already attached
  with push access and cloned, so the run went ahead on that.
- "Every commit since 2026-12-08" is 45 commits. The 2026-12-09 commits
  and the files they touch were read directly. The 2026-12-08 USB and
  mass storage commits were reviewed in a separate cold pass and its
  findings spot-checked against the source before inclusion (section 2.3).
- The IPv4 sweep was done twice, independently, and the two passes
  agreed on every imbalance either found. C1 was missed by both and came
  from the IPv6 pass, which met the same line there. The IPv6 sweep was
  done once; each frame-process finding from it was then re-read at the
  cited line.
- One premise in the brief does not hold for this tree: `exit` inside a
  `do` loop does not need `unloop`. `src/common/forth/value.fs` redefines
  `do` and `?do` to keep the leave address, limit and index as anonymous
  locals (lines 791 to 846); `exit` calls `word-exit-hook`
  (`src/m0/core.s` 779), which value.fs sets to `drop-locals` (604), and
  that drops every local of the word including the loop's; line 1017
  reads `\ Remove the loop variables (note that this is a no-op since
  EXIT does this now)` above `: unloop ( -- ) ;`. Every `setup_full*.fs`
  includes value.fs before anything in `extra/`. So `match-time-wait`'s
  `true exit` (net_ipv4.fs 4323) is correct as written. It would be wrong
  only if net_ipv4.fs were compiled against the kernel's own `do` in
  `cond.s`, which no build does.
- `try` was checked in `src/m0/exception.s`: the saved data stack pointer
  is taken after the xt is popped, so after a raise the stack is the
  word's N operands, as junk, with the exception on top. Upstream's own
  91270a04 (`2drop 0` to `2drop drop 0` after a two-operand `try`) agrees.

## Summary, most severe first

1. **This branch is four upstream commits behind and still has a stack
   leak upstream fixed on 2026-12-08.** `add-in-tcp-packet`,
   net_ipv4.fs 624 and net_ipv6.fs 627, lacks the `and` that 3feca158
   added: +1 cell on the frame-process task for each pass of the loop when
   a segment arrives while out-of-order segments are held. `tcp_client.fs`
   337 and `tcp_server.fs` 320 lack 91270a04's `2drop drop 0`. Merging
   brings a new upstream defect with it: b704e661's
   `prepare-faulted-state` has two stores without `!`
   (*upstream* `exception.fs` 60 and 66). Section 4.
2. **Two leaks on the HTTP tasks, one on an ordinary request.**
   `serve-dir`'s redirect branch exits without dropping `dir`
   (http_server_files.fs 224): +1 for every request that names a
   directory without its trailing slash. `parse-byte` leaves
   `parse-unsigned`'s value on an invalid percent escape (http_server.fs
   224): +1 for each URI matcher that reaches it, so `GET /%zz` leaks on
   every request. The HTTP task's data stack is 256 cells and overflows
   into its task structure the same way the frame-process task's did.
   Both are upstream's code. Section 1.3.
3. **Further imbalances on the frame-process task, reachable from the
   wire.** `process-ipv4-packet`'s default branch (2934, +1 for any
   accepted packet that is not ICMP, TCP or UDP), `tcp-mss@`'s default
   branch (net_misc.fs 1052 to 1055, +1 for a SYN with a malformed
   option), `process-fragment` (2924, -1 and a method call on a stray
   cell when a datagram reassembles), `apply-fragment` (2261),
   `process-ipv4-dhcpack` (4996, +1 for each DHCPACK without a DNS
   option). None is on the path a browser exercises; all can be provoked
   by a host on the link. Section 1.1.
4. **`index.html` is served for the tree's root only.** For any other
   directory `find-parent-dir` returns the directory as the leaf, so
   `use-index?` is never consulted and the listing is served. The commit
   message and SERVING_HTTP.md say every directory. Section 2.2.
5. **`http-main`'s new recovery does not call `endpoint-done`.** Where
   the exception arrives with received data unretired, the endpoint keeps
   its pending bit through the close and the re-listen, and
   `put-ready-endpoint` then never enqueues it: that server task stops
   serving. By inspection. Section 2.1.
6. **A retransmitted SYN never matches its half-open endpoint.**
   `try-ipv4-accept-endpoint` (net_ipv4.fs 1794) lacks a `swap`, so a
   second listening endpoint takes the duplicate. Upstream logic error,
   relevant to endpoint exhaustion under a browser. Section 1.5.
7. `reboot` can reach `flush-blocks` with the scheduler stopped and the
   block lock held by another task (2dac91c). Section 2.3.
8. IPv6 has eleven imbalances, seven on the frame-process task. None
   affects an IPv4-only build. Section 1.2.

## 1. Stack balance sweep

`+n` is cells left, `-n` cells taken from below the word. "Reach" is what
has to arrive or happen. "Wrong if" is what would have to be true for the
finding to be mistaken. Upstream master has every one of these unless
marked.

### 1.1 net_ipv4.fs and net_misc.fs, frame-process task

| # | File, line | Word, branch | Net | Reach |
| --- | --- | --- | --- | --- |
| A1 | net_ipv4.fs 623-624 | `add-in-tcp-packet`, each pass of `begin ... while ... repeat` | +1 a pass | TCP data arriving while out-of-order segments are held. Fixed upstream in 3feca158; not merged here |
| A2 | net_ipv4.fs 2934 | `process-ipv4-packet`, default branch of `case` | +1 | An IPv4 packet addressed to the device, to broadcast, or anything at all while in `dhcp-wait-offer`, with a protocol other than 1, 6, 17 |
| A3 | net_misc.fs 1052, 1054, 1055 | `tcp-mss@`, three early exits in the default branch of `case` | +1 | A SYN, a SYN+ACK, or an ACK in `TCP_SYN_SENT`, carrying an option other than END, NOP, MSS that is truncated or has length below 2 |
| A4 | net_ipv4.fs 2924 | `process-fragment`, reassembly complete | -1, and `clear-fragment` dispatched on the cell below | A fragmented datagram of 1500 bytes or less that reassembles |
| A5 | net_ipv4.fs 2261 | `apply-fragment`, total length differs from bytes | +1 | A fragment whose IP total length exceeds the frame |
| A6 | net_ipv4.fs 4996 | `process-ipv4-dhcpack`, DNS option absent | +1 | Each DHCPACK with netmask and router but no option 6. The ACK is not applied, so the client keeps asking |
| A7 | net_misc.fs 1115-1139, 1148-1172 | `find-fixed-dhcp-opt`, `find-var-dhcp-opt`: options exhausted without `DHCP_END`; truncated option that matches | `until` takes a flag from below; +3, +4 | A malformed DHCP reply with the client's xid |
| A8 | net_ipv4.fs 3628 | `process-ipv4-mdns-request`, name does not parse | +1 | mDNS enabled with a hostname, and a query with a malformed name |

Detail and fixes:

**A1.** `diff current-diff <` leaves a flag; the next line's `if` takes
only the second. Fix, as upstream:

```diff
               diff current-diff <
-              diff bytes + current-diff <= if
+              diff bytes + current-diff <= and if
```

Wrong if: line 623's flag were consumed elsewhere in the loop body. It is
not; lines 628-629 and 637-638 each have their own `and`.

**A2.** The stack is six operands and the selector;
`>r 2drop 2drop drop r>` drops five.

```diff
-        >r 2drop 2drop drop r>
+        >r 2drop 2drop 2drop r>
```

Wrong if: the method took five cells. It takes
`src-addr dest-addr protocol addr bytes self`, and `3 pick` reaching
`protocol` confirms six. `handle-frame` (5262 to 5271) filters on
destination address before the call, which is why IGMP to 224.0.0.x does
not reach it unless mDNS is enabled and the group is 224.0.0.251.

**A3.** In the default branch the option kind is still on the stack as
the `case` selector. The callers then take the kind as the MSS and leave
the real sequence number behind.

```diff
-          current-addr 2 + addr bytes + > if 0 false exit then
+          current-addr 2 + addr bytes + > if drop 0 false exit then
           current-addr 1+ c@
-          dup current-addr + addr bytes + > if drop 0 false exit then
-          dup 2 < if drop 0 false exit then
+          dup current-addr + addr bytes + > if 2drop 0 false exit then
+          dup 2 < if 2drop 0 false exit then
```

Wrong if: `of` did not drop the selector on a mismatch path, which is
what the `+to current-addr` / `endcase` pair on the normal path relies
on. Well-formed SACK-permitted, timestamp and window scale options take
the balanced path.

**A4.** `fragment-collect` is a member accessor, `( object -- addr )`.

```diff
-        fragment-collect clear-fragment
+        self fragment-collect clear-fragment
```

Wrong if: a cell were left for it by the line above. It is not:
`get-completed-packet` leaves five, `self` makes six, and
`process-ipv4-packet` takes six. With a 1500 byte MTU at both ends
nothing fragments a datagram that fits `fragment-buf-size`, so this needs
a host with a smaller MTU.

**A5.**

```diff
-        dup bytes <> if false exit then
+        dup bytes <> if drop false exit then
```

`handle-frame` clamps `bytes` to the total length (5259), so the test is
true only for a truncated frame.

**A6.** `find-var-dhcp-opt` returns `0 0 false`.

```diff
               dhcp-log? if
                 [: cr ." Did not find DNS server" ;] debug-hook execute
               then
-              drop
+              2drop
```

**A7.** Both loops are `begin bytes 0> if ... then until` with no `else`,
and the truncated option test pushes `0 false true` without leaving the
branch. Replacement for the body of `find-fixed-dhcp-opt`;
`find-var-dhcp-opt` is the same with `0 0 false true`:

```forth
    begin
      bytes 0> if
        addr c@ DHCP_END = if
          0 false true
        else
          addr c@ DHCP_PAD = if
            1 +to addr
            -1 +to bytes
            false
          else
            bytes 1 > if
              addr 1+ c@ { len' }
              bytes len' 2 + < if
                0 false true
              else
                addr c@ opt = if
                  len len' = if addr 2 + true true else 0 false true then
                else
                  len' 2 + +to addr
                  len' 2 + negate +to bytes
                  false
                then
              then
            else
              0 false true
            then
          then
        then
      else
        0 false true
      then
    until
```

**A8.** The quotation returns `name-equal? true` or `false false`.

```diff
-          ;] with-allot not if exit then { name-found? }
+          ;] with-allot not if drop exit then { name-found? }
```

### 1.2 net_ipv6.fs

Present in upstream master at the *upstream* line in brackets.

| # | Line | Word, branch | Net | Task, reach |
| --- | --- | --- | --- | --- |
| B1 | 3849 [3849] | `process-ipv6-ack-packet`, default branch `drop 2drop 2drop` | -1 | Frame-process. Needs the endpoint to leave the seven handled states between `find-connect-ipv6-endpoint` and the state read; `match-ipv6-connect?` has excluded `TCP_CLOSED` and `TCP_LISTEN`, and `TCP_CLOSING` and `TCP_TIME_WAIT` are never assigned |
| B2 | 626-627 [fixed] | `add-in-tcp-packet` | +1 a pass | Frame-process. As A1; this branch only |
| B3 | 4712 [4699] | `process-icmpv6-router-advertise-packet`, `dup 0= if exit then` | +1 | Frame-process. A router advertisement with lifetime 0 during discovery |
| B4 | 4310 [4297] | `process-ipv6-mdns-request` | +1 | Frame-process. As A8 |
| B5 | 3385, 3428 | `ipv6-multicast-addr-listen?`, `ipv6-addr-listen?`: stray `and` after `ipv6=` | -1 a pass | Frame-process. Only while an address is deprecated |
| B6 | 6431 [6418] | `refresh-valid`: `false intf-dhcpv6-set? !` without `self` | -1 a refresh, and a store to a low address | Frame-process. After a DHCPv6 address's valid time passes |
| B7 | 1252 | `age-out-mac-addrs`: `2@ -1. <> if` | +2 a pass, 32 a call | Callers of `resolve-ipv6-addr-mac-addr`, once a router advertisement has set a reachable time. The ageing never runs |
| B8 | 4904-4908 [4891-4895] | `resolve-dns-ipv6-addr`, cached error | +4 | User task |
| B9 | 1184, 1167-1173 | `allocate-dns-name-heap`, `save-dns-name` | +1, +1 | User task. As C3 |
| B10 | 2955 | constructor, `lock-size self mdns-hostname-lock init-lock` | +1, once | Creating task. As C1 |
| B11 | net_misc.fs 1052-1055 | `tcp-mss@`, as A3 | +1 | Frame-process |

Fixes: B1 `>r 2drop 2drop r>`; B3 `dup 0= if drop exit then`; B4 as A8;
B5 delete the `and` on each line; B6 `false self intf-dhcpv6-set? !`;
B7 `d<>` for `<>`, which turns on ageing that has never executed;
B8 `0= if true exit else 2drop 2drop then`.

The IPv4 ACK dispatcher's default branch, one of the four fixed on
2026-12-09, has the same narrow reach as B1. The measured gain of one
cell a connection is accounted for by the other three: `time-wait!` +2
at the FIN+ACK, the SYN's missing argument -1.

Also in net_ipv6.fs, not imbalances: `process-dhcpv6-decline` is declared
(2813) and called (6091) but never defined, so a DHCPv6 DECLINE with a
matching DUID and transaction raises on the frame-process task and ends
it; `validate-icmpv6-opt` (net_misc.fs 1194) loops forever on an option
of length 0; `process-ipv6-mdns-packet` (4229) passes
`ipv6-addr-matches-prefix?` its arguments in the wrong order.

### 1.3 http_server.fs and http_server_files.fs, HTTP tasks

| # | File, line | Word, branch | Net | Reach |
| --- | --- | --- | --- | --- |
| H1 | http_server_files.fs 219-225 | `serve-dir`, redirect branch | +1 | Any request naming a directory without its trailing slash |
| H2 | http_server.fs 224 | `parse-byte`, invalid percent escape | +1 for each matcher that reaches the escape | A URI containing `%` not followed by two hex digits |

**H1.**

```diff
       ." Connection: close" cr cr
-      exit
+      drop exit
     then
```

The cell survives the two `try`s in `serve-files`, each of which leaves
its `0` above it, and `with-output-and-type` and `with-input`, which keep
their saved hooks in locals. Wrong if: `serve-dir` were called with `dir`
already consumed; both call sites pass it.

**H2.** `parse-unsigned` returns `u success?` on failure too
(`src/common/outer.s` 1136 to 1148).

```diff
-        not if addr bytes + 0 0 false false exit then
+        not if drop addr bytes + 0 0 false false exit then
```

`match-uri?` (both matchers) takes five cells into locals and returns
`false` with the sixth beneath; `url-decode` likewise.

Checked and balanced: `http-main` on every arm including the new `try`
(section 2.1), `recv-data`, `handle-input`, `close-http`,
`parse-http-headers`, `http-first-header`, `do-http-key`, `serve-page`,
`add-output`, `send-output`, `serve-files`, `serve-file`,
`serve-file-header`, `use-index?`, `resolve-leaf-name`, `entry-name`,
`short-name?`, `content-type-for`, `find-parent-dir`, `strip-base`,
`filter-path`.

### 1.4 Other tasks, IPv4

| # | Line | Word | Net | Reach |
| --- | --- | --- | --- | --- |
| C1 | net_ipv4.fs 2782 | constructor: `lock-size self mdns-hostname-lock init-lock`; `init-lock` is `( addr -- )` | +1, once | The task creating the interface |
| C2 | 3895-3899 | `resolve-dns-ipv4-addr`, cached entry with non-zero response | +1 | Resolving a name whose cached result is an error |
| C3 | 1174; 1157-1163 | `allocate-dns-name-heap` after `x-allocate-failed`: `2drop 0 false 0` with two operands; `save-dns-name` does not drop the returned 0 | +1, +1 | DNS name heap full |
| C4 | 3880-3881 | `attempt-ipv4-dhcp-arp`: `task::timeout !` then `self swap` | -1 a wait | None: the word has no caller |
| C5 | tcp_client.fs 337, tcp_server.fs 320 | `2drop 0` after a two-operand `try` | +1 | Close timing out. Fixed upstream in 91270a04; not merged here |
| C6 | iperf_v02.fs 267 | `wait-connect-once`: `try to exception` leaves the two operands on a raise | +2 | Connect wait timing out. This branch's file |

Fixes: C1 delete `lock-size`; C2 `0= if true exit else drop then`;
C3 `2drop drop 0 false 0`, and in `save-dns-name` an `else drop` before
the `then` at 1162, with `to index` for `+to index` at 1163, which adds
an absolute index and can run past the cache; C4 delete the trailing
`task::timeout !` on 3880; C5 `2drop drop 0`; C6 add
`exception if 2drop then` after line 267.

The trailing `not if 2drop drop then` (3725) and `not if 2drop 2drop
then` (4012) after `send-ipv4-udp-packet-raw` are unreachable, because
each quotation ends in `true`; if reached they would underflow, since
`construct-and-send-frame` returns false only after the quotation has
consumed its cells.

### 1.5 Logic errors met during the sweep, upstream's

- net_ipv4.fs 1794, `try-ipv4-accept-endpoint`:
  `self endpoint-ipv4-remote@ src-port = src-ipv4-addr = and` compares
  the port flag with the address. `match-ipv4-connect?` (1823) has the
  `swap`. A retransmitted SYN therefore never matches its
  `TCP_SYN_RECEIVED` endpoint and the next listening endpoint accepts it,
  or it is refused. Fix:
  `self endpoint-ipv4-remote@ src-port = swap src-ipv4-addr = and`.
- net_ipv4.fs 567-569, `join-complete-packets`: both `move`s copy
  `count` entries where `total-count count -` remain. Wrong when more
  segments stay held than were joined.
- net_ipv4.fs 2259: `$F 5 max and` is `15 and`.
- net_misc.fs 1040: `tcp-mss@` walks options to the end of the segment
  rather than the header.
- net_ipv4.fs 5200-5212: the SYN_SENT and SYN_RECEIVED retransmissions
  go through `send-ipv4-basic-tcp` without the MSS option, and the
  SYN_SENT one puts the MSS constant in the window field.
- http_server.fs 820-822: `serve-invalid` for a missing URI is not
  followed by `exit`, so the matchers run and a second 404 follows.

### 1.6 Checked and found balanced

net_ipv4.fs, traced on every branch: `<out-packets>` and `<in-packets>`
other than A1; the address map; the DNS cache other than C3; every
`<ipv4-endpoint>` method including the `case` defaults at 2012 and 2085;
`time-wait!`; `process-ipv4-tcp-packet` (default `nip` five times is
right); `find-listen-ipv4-endpoint`; `find-connect-ipv4-endpoint`;
`process-ipv4-syn-packet` on both arms after the fixes;
`send-ipv4-syn-ack`; `send-ipv4-rst-for-syn-packet`;
`send-ipv4-rst-for-packet`; `send-ipv4-rst`; `send-ipv4-basic-tcp` and
`send-ipv4-tcp-with-mss` (the `-rot 9 pick` and `6 pick` reach the cells
the comment names); `process-ipv4-syn-ack-packet`;
`process-ipv4-ack-packet` (default now `>r 2drop 2drop r>`);
`process-ipv4-fin-ack-packet`; `process-ipv4-basic-ack`; the seven
per-state ACK handlers; the four FIN handlers; both FIN replies;
`process-ipv4-rst-packet`; `process-ipv4-udp-packet`;
`process-ipv4-dns-packet`; `process-ipv4-mdns-packet`;
`process-ipv4-dns-answers`; `send-ipv4-mdns-answer`;
`process-ipv4-icmp-packet`; `process-ipv4-echo-request-packet`;
`construct-and-send-frame` and the two IPv4 wrappers;
`resolve-ipv4-addr-mac-addr`; `send-ipv4-arp-request`;
`send-ipv4-dns-request`; both UDP send words; `with-endpoint-queue`;
`put-ready-endpoint`; `wait-ready-endpoint`; `get-ready-endpoint`;
`endpoint-done`; the allocate words; `add-time-wait`; `match-time-wait`;
`refresh-time-wait`; `close-tcp-endpoint`; `wait-endpoint-closed`;
`send-fin`; `send-tcp-endpoint`; `send-data-ack`; the DHCP senders;
`process-ipv4-dhcp-packet`; the DHCP refresh words and jump table;
`refresh-interface`; both `handle-frame`s; `handle-refresh`;
`send-arp-response`. Every `try` that swallows `x-timed-out` in the file
drops the right count; C4's fault is the line before its `try`.

frame_process.fs: the loop's two `try`s. An exception inside a handler
restores the stack, so only normal returns accumulate.

Declarations whose comment disagrees with the implementation, not
imbalances and left as they are: `in-packets-window@` (400, returns a
cell), `increase-endpoint-timeout` (1363, returns nothing),
`init-tcp-stream` (1465, takes four), `match-time-wait` (2626, returns a
flag).

### 1.7 Not checked

- `[ debug? ]` blocks were read but not traced with the same care;
  `debug?` is false.
- Leaf words taken at their declared effect: `put-tx-frame`, the sema and
  lock words, `cbit@`, `cbis!`, heap `free`.
- What lies beneath the frame-process task's stack base, and so what the
  -1 cases read and overwrite.
- net_mqtt.fs, the `pico_w_*` tools, `tcp_client.fs` and `tcp_server.fs`
  beyond the one line in C5.

## 2. The changes since 2026-12-08, read cold

### 2.1 2026-12-09, files named in the brief

**lock.fs, `claim-lock` (4455fbd). Correct by inspection.**
Still-queued arm: `remove-lock-wait` true, priority restored from
`get-priority` over the held-locks chain where there is one and from
`task-saved-priority@` otherwise, which is the same rule
`restore-priority` applies; `ram-here` restored before the raise; the
raise happens inside `with-slock`, which releases on an exception
(slock.fs 85). Granted arm: the only other caller of `remove-lock-wait`
is `release-lock`, which then runs `next-lock-hold` and so
`register-holder` for the waiter, so "not in the list" does mean "fully
registered"; `ram-here` is restored on the common path at 324.
`get-priority`, `task-saved-priority@`, `task-priority!` and `for-task@`
exist with the signatures used. Residual, minor: a holder that
registered a second lock while the waiter was queued keeps the waiter's
priority until its next release.

**lock.fs, release record (e59db05).** Balanced.
`released-unowned-lock`, `-holder` and `-releaser` are never initialised,
so `lock-release-diag` prints whatever RAM held until the first failure
and nothing distinguishes that from a record. Proposed, after the
variables:

```forth
  : init-lock-diag ( -- )
    0 released-unowned-lock ! 0 released-unowned-holder !
    0 released-unowned-releaser !
  ;
  initializer init-lock-diag
```

**http_server.fs, `http-main` recovery (cf52c50).** Balanced on all four
paths: handler returns; handler raises, close succeeds; handler raises,
close raises; and the existing timed-out wait. Three things:

1. `endpoint-done` is not called. `close-http` calls it when
   `endpoint-rx-offset` is not -1, and the recovery replaces
   `close-http`. `recv-data` retires the data only when all of it fitted
   `http-buffer` (512 bytes); a browser's request headers often do not.
   An exception after that leaves the endpoint with its pending bit set.
   Nothing but `endpoint-done` clears it (net_ipv4.fs 1647; `free-endpoint`
   and `listen-tcp` do not), and `put-ready-endpoint` (4069) only signals
   an event for a pending endpoint without enqueuing it, so
   `wait-ready-endpoint` never sees it ready again. Proposed:

   ```diff
                      1 http-abandoned-count +!
   +                  self endpoint-rx-offset @ -1 <> if
   +                    endpoint self http-interface @ ['] endpoint-done try
   +                    if 2drop then
   +                  then
                      timed-out-close-delay timeout !
   ```

   Wrong if: something on the close or re-listen path cleared
   `endpoint-queue-state`. The only other write is the constructor's.
2. Where `close-tcp-endpoint` itself raises, the endpoint is not freed
   and `init-http-state` allocates another, so one of the eight is lost.
   Upstream's timed-out path has the same property.
3. The comment says the timeout can come from "a wait in the receive or
   send path". `send-tcp-endpoint` runs under
   `task::no-timeout task::with-timeout` and swallows its own wait's
   timeout, so it cannot. The sources are `do-http-key` reaching
   `wait-ready-endpoint` and `close-tcp-endpoint` inside `close-http`,
   which raises at once from `with-timeout-from-start` when the task's
   timeout is 0. Comment left as it is.

`http-abandoned-count` and `http-abandoned-exception` are written in
`init-http-servers`. `http-abandoned.` before `start-server` executes
whatever the second holds. The `+!` from seven tasks is not atomic; it is
a diagnostic count. Proposed, in the internal module:

```forth
    : init-http-abandoned ( -- )
      0 http-abandoned-count ! 0 http-abandoned-exception !
    ;
    initializer init-http-abandoned
```

**http_server.fs stack sizes.** The comment's "472 bytes were seen in
use" would include any cells H1 or H2 had left by then.

**http_server_files.fs, `serve-file-header` (007c9bb). Correct.**
`format-unsigned` is `( c-addr u -- c-addr bytes )`
(`src/common/strings.s` 388), which is how it is called. It formats in
the task's `base`; a 32 bit value fits the 12 bytes in any base from 8
up. The
buffer is used under `files-lock`.

### 2.2 2026-12-09, `use-index?` and the index branch (7e38c6e)

`use-index?` is balanced on all four exits, and the `try` with one
operand is followed by the right `drop`.

The branch that calls it is taken only when `leaf-name` is empty, and
`find-parent-dir` returns an empty leaf only for a path of one byte. For
`/words/` it strips the trailing slash and returns parent `/`, leaf
`words` (lines 132 to 146), after which `dir?` succeeds and `serve-dir`
lists it. So only the tree's root gets its `index.html`. Wrong if:
`find-parent-dir` returned an empty leaf for a path ending in a slash; it
does for none longer than `/`.

Proposed, with H1 applied. After `use-index?`:

```forth
  \ Serve a directory: its index file where it has one and the request
  \ named it with a trailing slash, otherwise its listing or redirect
  : serve-dir-or-index { dir -- }
    path-buf path-buf-bytes + 1- c@ [char] / = if
      dir use-index? if
        index-name dir resolve-leaf-name leaf-file dir open-file
        leaf-file ['] serve-file try
        leaf-file close-file
        leaf-file destroy
        ?raise
        exit
      then
    then
    dir serve-dir
  ;
```

and in `serve-files`:

```diff
               path-buf path-buf-bytes find-parent-dir 2nip { D: leaf-name }
-              leaf-name nip 0= if
-                parent-dir use-index? if
-                  path-buf path-buf-bytes find-parent-dir 2nip to leaf-name
-                then
-              then
               leaf-name nip 0= if
-                parent-dir serve-dir
+                parent-dir serve-dir-or-index
               else
```

```diff
                     leaf-name leaf-dir parent-dir open-dir
-                    leaf-dir ['] serve-dir try
+                    leaf-dir ['] serve-dir-or-index try
```

`leaf-file` is free on both paths. Untested.

**frame_process.fs probes (7cecaeb, eecaf5e, 42bf30d).** Balanced;
`depth` and `dump ( start end -- )` are used correctly. The variables
belong to the module, not the object, so two `<frame-process>` instances
share them and `leak-probe-depth` would be meaningless with two
interfaces running. `leak-frame` receives 64 bytes whatever the frame's
length, so a short frame is followed by stale bytes. `frame-leak-diag`
before `run-frame-process` prints uninitialised RAM. A cell consumed
shows as a negative count, which is right.

**net_ipv4.fs `endpoints.` (14d760f). Correct.** `intf-endpoints`,
`endpoint-state`, `endpoint-local-port` and `endpoint-remote-port` are in
`net-ipv4-internal`, imported at line 1280. `endpoint-tcp-state@` takes
no lock (1666). An ephemeral local port prints negative, as it is stored.

**net_ipv4.fs fixes (c42abf0, 70b05ac). Correct**, and consistent with
the measurement in UPSTREAM_NOTES item 20.

**net_config.fs (b2b0e25).** Eight endpoints of 6000 bytes are roughly
50 KB in the interface object and seven servers roughly 63 KB in stacks,
dictionaries and buffers. The file is shared with the CYW43 and ENC28J60
builds on the RP2040. The comment's question about 12000 hanging the
board was written before items 19 and 20 were found and is still open.

**usb_core.fs interrupt priority (2ca5884). Correct.** `NVIC_IPR_IP!`
is `( priority u -- )`; SysTick is `$00` and PendSV `$FF` (task.fs 2469
to 2471). What SysTick can now interrupt: `task-systick-handler` (task.fs
2187) advances counters and pends PendSV, and touches nothing the USB
handler does. Other `$00` interrupts can also now pre-empt the handler;
none in `src/rp_common/forth/usb_*.fs` shares state with it. Not checked:
drivers outside those files.

### 2.3 2026-12-08, USB and mass storage, from the separate pass

No stack imbalance and no wrong word name or signature was found in that
day's code. Read again here at the cited lines: A, B, D, E, the
usb_core.fs 1317 item and the documentation items that were then
corrected. C and F were not.

- **A. `reboot` and the block lock (2dac91c), medium.** The reboot hook
  (usb_core.fs 1412) runs the saved hook first, which on a two-core build
  ends in `prepare-reboot` (`1 in-critical !`, `hold-core`), and then
  `detach-usb-classes`, whose `detach-msc` (usb_class_msc.fs 970) calls
  `flush-blocks` under `blk-lock`. If another task holds that lock,
  `claim-lock` queues and pauses, no switch happens under `in-critical`,
  `check-timeout` is false, and the claim returns as though granted; the
  flush runs unlocked and `release-lock` raises `x-not-currently-owned`
  out of the hook, before the reset. Not exercised. Wrong if the saved
  hook does not stop the scheduler before the class hooks run. Minimal
  change so `reboot` always completes:

  ```forth
  : detach-msc ( -- )
    blks if blks ['] flush-blocks try if drop then then
  ;
  ```

  The fuller change is to run the class hooks before the saved hook.
- **B. usb_class_msc.fs 797**: the periodic `flush-blocks` is outside
  `ep4-try`, so a raising block device still ends the EP4 task there.
- **C. usb_class_msc.fs 531, 553, 604**: the no-medium branches send the
  status at once and skip the announced data phase, the case 3bf0d2f
  removed elsewhere. Replace `SCSI-response` with
  `SCSI-request-sense-data-no-medium SCSI-check-condition-response`.
- **D. usb_ncm_files_ipv4.fs 132-136, `format-site-medium`**: the last
  sectors of the format stay in the write-back cache. Add
  `msc-blocks block-dev::flush-blocks` after the format.
- **E. usb_core.fs 1374-1381, `usb-orderly-detach`**: the three flags are
  cleared before `detach-usb-classes`, and `usb-set-modem-offline`
  (usb_class_cdc.fs 208) is gated on two of them, so the CDC notification
  the comment describes is never sent.
- **F. usb.fs 56-67, 95-106, 199**: with CDC deselected at boot,
  `usb-console` and the `with-usb-*` words install a handler that uses
  endpoint profiles only `configure-cdc` initialises. Uncertain.
- **Flash and RP2350-E10**: none of the commits erases or programs flash
  directly; the class flags are dictionary constants written by the
  kernel's own path. E10 has no bearing: nothing builds a UF2, uses a
  partition table or erases block 0.
- Older than 2026-12-08: usb_core.fs 1317,
  `USB_SIE_STATUS USB_SIE_STATUS_DEVICE_CONNECTED and if`, has no `@`, so
  it tests the register's address and is always true.

Checked and correct in that pass: descriptor field counts for all three
classes and the 256 byte configuration buffer; `find-flag` and the class
flag reads; `lba-range-valid?`; every branch of `SCSI-command`;
`ep4-try` and `ep4-recover`; CSW residue; sense data; the ten
`setup_full_usb_all.fs` files, which differ from their boards'
`setup_full_usb.fs` by one identical block; every `module::word` the
guides name.

## 3. Comments and documentation

Corrected and committed (72bcbaa, 36a3dc7):

| File | Was | Now |
| --- | --- | --- |
| BRINGING_UP_USB_NCM.md, "A RST on the server port" | `max-endpoints` 4, three servers, three endpoints healthy; half-open endpoint not reaped; `send-ipv4-rst-for-packet`; three defects "none fixed here" | 8, seven; reaped after `close-delay`; `send-ipv4-rst-for-syn-packet`; the first two fixed by upstream 787b11f6 |
| SERVING_HTTP.md, "Limits worth knowing" | RST discarded by the client; `TCP_SYN_RECEIVED` never reaped | refusal; reaped after five seconds |
| SERVING_HTTP.md, two places | flush on SYNCHRONIZE CACHE | START STOP UNIT, timer, detach (2dac91c) |
| SERVING_HTTP.md, "Watch for" | `serve-dir` has no `</a>` | removed; it has |
| SERVING_HTTP.md, "A handler" | `with-output` | `with-output-and-type` |
| docs/words/usb_ncm.md | `ncm-stage-on?` false at boot | true (`init-ncm`) |
| frame_process.fs 237 | 228 to 232 bytes as the path's need | includes leaked cells; need not measured |
| net_config.fs 57 | RAM cost for four endpoints | for eight |
| net_ipv4.fs 2480 | `send-ipv4-syn-ack` declared with five cells | six |
| usb_ncm_endpoint_probe.fs 42 | three listening | seven |
| usb_ncm_files_ipv4.fs 32 | `init-file-server` | `init-fs` |

Recorded, not changed:

- SERVING_HTTP.md names `usb-ncm-probe::dump-endpoints`
  (`net_tools/usb_ncm_endpoint_probe.fs`), as does BRINGING_UP_USB_NCM.md.
  `net-ipv4::endpoints.` now gives the same information for any
  interface without `learn-endpoints`. Both are kept.
- SERVING_HTTP.md 266 says a directory request is answered with that
  directory's `index.html`. True for the root only (section 2.2). Left,
  since the code is what should change.
- SERVING_HTTP.md 190 and usb_ncm_files_ipv4.fs 95: "an initializer runs
  before the device attaches". `init-usb` attaches earlier in the init
  chain than `init-msc-medium`; the medium follows shortly and
  `medium-changed?` covers the gap. Not verified closely enough to edit.
- usb_core.fs 1368: the CDC half of the comment (item E above).
- usb_device.fs 50, 143: the mini-dictionary is re-saved only when the
  newest flash word is not in it, not "at every boot".
- docs/words/console.md 185 documents `usb-special-enabled`; the word is
  `usb-special-enabled?`.
- http_server.fs 663: "receive or send path" (section 2.1).

The abandoned theories were searched for in the four guides, docs/words
and the comments of the files changed that day. None is stated as fact.
The two places that leaned on a stack depth seen at a panic are the
frame_process.fs comment and the last paragraph of UPSTREAM_NOTES item
20; both now say what the figure includes.

## 4. UPSTREAM_NOTES items 19 to 21 against upstream master 3feca158

Edits committed in bccb352.

**Item 19. Holds.** Both arms are in upstream `lock.fs`, lines 282 to
297. Line reference added.

**Item 20. Holds, with two line numbers corrected.**

| Claim | Upstream | Result |
| --- | --- | --- |
| `time-wait!` has no store | net_ipv4.fs 2187 | present |
| net_ipv6.fs has the store | 2282 | present |
| SYN passes five cells | 2996 | present |
| SYN, no listener, `0` not dropped | 2999 | present; notes said 2998 |
| net_ipv6.fs drops it | 3553 | present; notes said 3552 |
| ACK default `drop 2drop 2drop` | 3212, net_ipv6.fs 3849 | present |
| stack `1024 256 1536` | frame_process.fs 197 | present |

The closing sentence, that the 256 byte stack "is itself close to its
limit", does not follow from its evidence: the 228 to 232 bytes were read
at panics the item attributes to accumulated cells. Reworded. A note was
added on the narrow reach of the ACK default branch, on 3feca158's `and`
fix not being merged here, and a subsection listing the imbalances of
section 1 that are in upstream master, with upstream line numbers and
marked as found by inspection and not exercised on hardware.

**Item 21. The main claim holds; the last paragraph does not.**
`recv-data` and `handle-input` are outside any `try` at upstream
http_server.fs 650 and 651. The `2drop 0` leak was fixed upstream in
91270a04, in `http_server.fs` 662, `tcp_client.fs` 343 and
`tcp_server.fs` 326. Rewritten in the past tense with the commit.

**The branch against upstream.** Merged through c09176d3. Missing:

| Upstream commit | Content | Effect of its absence here |
| --- | --- | --- |
| b704e661 | exception.fs saves and restores the type, flush and error hooks | none yet; brings the two missing `!` |
| ec08fe89 | TCP_LAST_ACK compares with `local-seq 1+`; FIN reply acks `endpoint-ack@`; HTTP, TCP client and server buffer handling | this branch has the earlier form of each |
| 91270a04 | `2drop drop 0` in three files | C5 |
| 3feca158 | the `and` | A1, B2 |

Upstream `exception.fs` 60 and 66, for the note upstream will need:
`flush-console-hook @ saved-flush-console-hook` and
`error-flush-console-hook @ saved-error-flush-console-hook` lack `!`.
`prepare-faulted-state` leaves four cells for each fault and
`restore-hooks` (86, 92) then loads two variables never written into the
flush hooks.

## 5. Staging series: proposed layout

Proposal only. Nothing was moved.

### 5.1 Before cutting the series

1. Merge upstream b704e661 to 3feca158 into the working branch, so the
   series is this branch minus upstream master and nothing else. The
   conflicts are in `http_server.fs` (ec08fe89 reworks the buffer this
   branch's `do-http-key` also changed), `tcp_client.fs` and
   `tcp_server.fs`.
2. Apply and test on hardware whichever of the section 1 and 2 fixes are
   to be offered, so each commit can say "exercised" or "by inspection".
3. Populate the staging repository with upstream's history rather than a
   snapshot of its tree, so upstream can fetch the series as commits on
   its own master.

### 5.2 The series

Each commit builds on its own. Fixes come first and carry no
diagnostics; a fix found with a diagnostic names it in the message.

| # | Commit | Contents |
| --- | --- | --- |
| 1 | lock: timeout path of claim-lock | `src/common/forth/lock.fs`, the two arms only. Item 19 |
| 2 | exception: store the two flush hooks | upstream `exception.fs` 60, 66 |
| 3 | zeptoIPv4: four imbalances in TCP handling | net_ipv4.fs: `time-wait!`, SYN argument, SYN no listener, ACK default. Item 20, exercised |
| 4 | zeptoIPv6: ACK dispatcher default | net_ipv6.fs 3849. By inspection |
| 5 | zeptoIP: imbalances on received packets | A2 to A8, B3 to B6, one commit a word if upstream prefers. By inspection until tested |
| 6 | zeptoIP: imbalances off the receive path | C1 to C4, B7 to B10 |
| 7 | zeptoIPv4: match a retransmitted SYN | net_ipv4.fs 1794 |
| 8 | http_server: keep the task when a request raises | `http-main` with the `endpoint-done` change; the count and exception variables only if upstream wants them, else in commit 24 |
| 9 | http_server: two imbalances | H1, H2 |
| 10 | http_server_files: content type by extension | replaces `text/text` |
| 11 | fat32: read long file names | `fat32.fs` `dir-long-name@`, `docs/words/fat32.md` |
| 12 | http_server_files: long names, index file, cache header | with the section 2.2 change |
| 13 | block: remember recently used sectors | `block.fs` |
| 14 | http_server, frame_process: stack and buffer sizes | 1024/2048 stacks, 4096 output and file buffers. States that the old sizes were not shown to be too small on a balanced stack |
| 15 | usb: split core from CDC | `usb_core.fs`, `usb_class_cdc.fs`, `usb_device.fs`, `usb.fs`, `usb_constants.fs`; removes `usb_core_and_cdc.fs`; the existing setup files. No behaviour change intended |
| 16 | usb: classes chosen at boot | class flags, `find-flag`, setup files |
| 17 | usb: mass storage class | `usb_class_msc.fs` with write protect, eject and detach flush, data phase handling, block device exceptions |
| 18 | usb: orderly detach and reboot hook | with the section 2.3 A and E changes |
| 19 | usb: interrupt priority | `usb-irq-priority` |
| 20 | usb: CDC-NCM class | `usb_class_ncm.fs` |
| 21 | usb: setup files for the class combinations | the `setup_full_usb_all`, `_usb_ncm`, `_usb_ncm_msc`, `_ncm_only` files for the ten platforms |
| 22 | zeptoIP over NCM | `extra/rp_common/usb_ncm/usb_ncm_frame.fs`, `usb_ncm_all.fs`, `simple_usb_ncm_net_ipv4.fs`, `usb_ncm_net_ipv4_all.fs`, `net_tools/usb_ncm_ipv4_base.fs`, `usb_ncm_http_ipv4.fs`, `usb_ncm_files_ipv4.fs` and their `_all` loaders |
| 23 | docs | `docs/words/usb_device.md`, `usb_ncm.md`, `docs/index.rst`, the `BUILDING_AND_USING_ZEPTOIP.md` section, and the `README.md` line reworded so it does not point at guides that are not offered |
| 24 | diagnostics: inline measurement points | section 5.3 |
| 25 | diagnostics: stand-alone tools | section 5.4 |
| 26 | iperf | `net_tools/iperf_v02.fs` as `iperf.fs`, `README_IPERF.md`, `usb_ncm_iperf_all.fs`; with C6 |

Offered separately, for upstream to take or leave: `net_config.fs`
(`max-endpoints` 8, `max-endpoint-in-size` 6000). It changes RAM use on
every zeptoIP platform: with commit 14's sizes, zeptoIP and the HTTP
server go from roughly 25 KB to roughly 110 KB. The long comment is a
record of this branch's experiments.

### 5.3 Measurement points that stay inline

Two rules: each is marked the same way, and each costs nothing when off.

- A marker comment on the line above every inline point:
  `\ DIAG <name>:` followed by what it records, so `grep -rn '\\ DIAG'`
  lists them all and `extra/rp_common/diagnostics/README.md` can index
  them by name.
- Points on a hot path compile under a constant in `net-config`,
  following `debug?`, `tcp-log?` and `dhcp-log?`:
  `false constant frame-process-probe?`, with the variables and the
  stores inside `[ frame-process-probe? ] [if] ... [then]`. This applies
  to `DIAG frame-depth` (depth at the top of the loop and its maximum)
  and `DIAG frame-leak` (depth across `process-frame` and
  `process-refresh`, with the latest frame).
- Points on a failure path stay unconditional, since they cost three
  stores when something has already gone wrong: `DIAG lock-release`
  (lock, holder and releaser when `release-lock`'s ownership check
  fails), `DIAG http-abandoned` (count and latest exception),
  `DIAG msc-faults` and the SYNCHRONIZE CACHE and START STOP counters.
- The variables stay with the code that writes them and are zeroed by an
  initializer. The words that display them move to the diagnostics
  directory: `frame-leak-diag`, `lock-release-diag`, `http-abandoned.`.
  If the probe variables are to serve more than one interface they
  become members of `<frame-process>`.

### 5.4 `extra/rp_common/diagnostics/`

| File | From | Purpose |
| --- | --- | --- |
| `README.md` | new | one paragraph a tool, the `DIAG` index, what each needs loaded |
| `frame_process_diag.fs` | `frame-leak-diag` out of frame_process.fs | display the depth and leak probes |
| `lock_diag.fs` | `lock-release-diag` out of lock.fs | display the release record |
| `ipv4_endpoints.fs` | `endpoints.` out of net_ipv4.fs | list endpoint states; imports `net-ipv4-internal` itself, so net_ipv4.fs carries no diagnostic |
| `usb_ncm_endpoint_probe.fs` | `net_tools/` | learn, dump, count free, probe-listen. Overlaps `endpoints.`; one of the two could go once the other covers both uses |
| `usb_ncm_frame_echo.fs` | `usb_ncm/` | frame-layer echo for round trip timing |
| `usb_ncm_files_timing.fs` | `net_tools/` | time `read-file` apart from the send path |
| `http_diag.fs` | `http-abandoned.` out of http_server.fs | display the abandoned request count |

The NCM stage timing (`ncm-stage-on?`, `ncm-stage-report.`) is part of
the class and documented in `docs/words/usb_ncm.md`; it stays where it is
and gets `DIAG` markers.

### 5.5 Stays in the working fork

- `MEASUREMENTS.md`, `BRINGING_UP_USB_NCM.md`, `SERVING_HTTP.md` with
  `USB_START_HTTP.png`, `tools/dev_dbuf/`.
- `UPSTREAM_NOTES.md`, which goes upstream as issues: one each for the
  open items 4 to 16 and 18, one for 19, one for 20 with its subsection
  split by file, one for 21, and one for `exception.fs`.
- This report.
- `checks/`: three of the five are hand-written models that the README
  says drift from the source. `check_forth_order.py` and
  `check_compile_state.py` read the real files and could be offered with
  commit 15 if upstream wants them; the owner's call.
- `net_tools/iperf.fs`, superseded by `iperf_v02.fs`.
- `tools/dev_dbuf/__pycache__/dev_dbuf_host.cpython-313.pyc` is tracked.
  It belongs in neither repository; not removed here.

## Not done

- Nothing was compiled or run; every "balanced" above means traced by
  reading.
- net_ipv6.fs was swept once. The four user-task findings and the three
  non-imbalance items in section 1.2 were re-read at the cited lines but
  not traced a second time end to end.
- Known RP2040 and RP2350 USB errata were not reviewed against
  usb_core.fs.
- No issue or pull request was opened anywhere, and nothing was pushed
  other than to `usb-core-updates`.
