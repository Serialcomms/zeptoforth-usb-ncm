# Checks

Five static checks over the USB NCM work, plus the on-device probe they
cannot replace. Run from the top of the tree:

```
checks/run_all.sh
```

or individually, `python3 -I checks/check_forth_order.py` and so on. No
dependencies beyond Python 3. `-I` is used because these read files from the
tree and there is no reason to let the working directory contribute modules.

## What these are, and are not

Two of them parse the actual Forth sources:

| check | reads |
| --- | --- |
| `check_forth_order.py` | the 25 files in include order |
| `check_compile_state.py` | the USB sources under `src/` and `extra/` |

The other three are **hand-written Python models** of what the Forth does.
They do not read the sources and do not compile anything, so they verify
that the design is self-consistent, not that the code implements it. They
drift the moment the Forth changes without them, and a passing run says
nothing about a change made only in the `.fs` file. Treat them as a
specification that happens to be executable.

Nothing here replaces running the thing on hardware. Every defect that
actually stopped the link — a MAC address shared with the host, an
interface rebuilt under a running server, the endpoint process consuming
the ready-endpoint queue — passed all five checks.

## The checks

### check_forth_order.py

Forth compiles in one pass, so a word must be defined before it is used.
Splitting a 1500-line file by hand is where that breaks. This walks the
include order and flags any use of a word from these files that precedes
its definition. Currently 1610 words across 25 files.

Add new files to its `FILES` list in load order, or they are not checked.

### check_compile_state.py

Two things, both of which have caused a hard failure on device.

`[if]` is immediate and takes its flag when it is compiled. Outside a
definition a preceding constant is executed, so the flag is on the stack.
Inside a definition that constant is *compiled* instead and `[if]` finds an
empty stack — a stack underflow during upload, with nothing said about
why. The fix is to bracket the flag, as zeptoforth's own sources do:

```forth
: u@ ( adr -- x )  [ rp2350? ] [if] ... [else] ... [then] ;
```

This caught exactly that in `: init-usb`, where `usb-cdc? [if]` had to
become `[ usb-cdc? ] [if]`.

It also checks the integrity of `create`-built data areas measured with
`here`. Defining a word between the `,`s of such a table puts that word's
header and code inside the data area, so the measured length is wrong and
later entries are stranded past it. That produced a hard fault in
`usb-send-string-descriptor` with a string-descriptor count of 17 instead
of 4.

### check_descriptors.py

Models the descriptor emission in `usb_device.fs` — interface numbering
allocated in order to whichever of CDC, MSC and NCM are present — and
checks all seven combinations produce a well formed descriptor set. It also
asserts the default combination (CDC+MSC, 98 bytes) is still
byte-identical to the descriptors the stack produced before the core/class
split, which is what made that refactor safe to believe.

### check_ntb.py

Models the NTB-16 encode and decode. The Forth builds blocks holding one
datagram and must read blocks holding any number, so both directions are
covered: frames round-tripped through encoder and decoder, blocks built the
way a host builds them, and malformed blocks checked to be rejected without
reading outside the receive buffer — a table chain pointing at itself, a
datagram longer than an Ethernet frame, lengths past the block end. 48
cases.

### check_interface_logic.py

Models the interface and alternate-setting logic in `usb_core.fs`,
including the NCM data interface with two alternate settings that the
class-registry rework exists to support, and the bounds on
`max-usb-interfaces`. 24 cases.

## The on-device probe

`extra/rp_common/diagnostics/usb_ncm_endpoint_probe.fs`, loaded after the net
layer. zeptoIP has `net-config::max-endpoints` endpoints for the whole
interface and no way to see what holds them, and a failed listen is silent,
so a server can report itself started while nothing is listening.

```forth
usb-ncm-net::init-dhcp-ipv4
usb-ncm-probe::learn-endpoints        \ while they are all still free
usb-ncm-probe::dump-endpoints
usb-ncm-http::start-http-server
usb-ncm-probe::dump-endpoints         \ expect three at state 1 port 80
```

- `free-endpoints` — how many can be allocated, taking them and giving them
  straight back. Do not run it while a connection is being set up; it will
  take whatever the server was about to use.
- `learn-endpoints` — records the endpoint addresses while they are all
  free, so they can be inspected later once a server holds them. They are
  fixed slots in the interface, so the addresses stay valid.
- `dump-endpoints` — state and local port for each. `try-ipv4-accept-endpoint`
  takes a SYN only at `TCP_LISTEN` or `TCP_SYN_RECEIVED` with a matching
  port, so those two fields decide whether a server is reachable. An
  endpoint at `state 4` is a connection nothing is serving.
- `probe-listen` — listen on a port and leave it listening, with no server
  task. A host connecting to it should complete its handshake and then sit
  idle. This is how the accept path was separated from the server.

It compiles to RAM, following whatever state the loader left, so it needs
reloading after every reboot. It refuses to run before
`init-usb-ncm-net` has built the interface, because `my-interface` holds
whatever SRAM powered up as until then.

`task::dump-tasks` is worth knowing alongside it: three `http` tasks parked
`indefinite` while a connection sits in `TCP_ESTABLISHED` is the signature
of the ready-endpoint queue being consumed by something else.

## Caveat

These checks had four bugs of their own during this work: a `value` regex
matching inside `setup-value`, a `constant` inside a `." …"` message read as
a definition, `member` and `method` not recognised as definers, and — worst
— the first version of the `create`/`here` check stopping at the first
measurement, so it missed the very bug it was written for. A check that
passes is weaker evidence than it looks.
