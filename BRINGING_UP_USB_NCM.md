# Bringing up the USB NCM link on the RP2350

The USB CDC-NCM function carries Ethernet frames over the board's own USB
port. It is part of the USB stack in the image rather than a module loaded
on top, so changing its code means rebuilding the Forth layer on the
board; changing which classes the device offers does not, as the next
section describes. This is the sequence for a rebuild from a clean board,
with what to check at each stage.

For the network side once the link is up, see the USB NCM section of
`BUILDING_AND_USING_ZEPTOIP.md`.

## Selecting USB classes

`usb_device.fs` is the only file that knows which classes a build presents,
and the selection is made twice over. A setup file sets the build's
defaults by defining any of `usb-cdc?`, `usb-msc?` and `usb-ncm?` before
including it; whatever is left undefined takes the default, which is the
console and mass storage. Then at every boot the flash dictionary is
searched for `use-usb-cdc?`, `use-usb-msc?` and `use-usb-ncm?`, so the
selection can be changed from the console without rebuilding:

```
compile-to-flash
false constant use-usb-ncm?
commit-flash
usb-core::usb-detach-reboot
```

`commit-flash` matters: flash writes are buffered, and a reboot before the
flush loses the definition. A name not found takes the build's default;
redefining one shadows it, so the latest compiled value wins, any number
of times. Two guards apply: a build whose console is on USB keeps CDC
whatever the flags say, and a selection with nothing in it falls back to
the build's defaults. `usb-device::usb-classes` prints what a boot
selected, and is the authoritative check — reading a flag constant at the
console can show a stale value after reboots, for the mini-dictionary
reason under "Things that are not what they look like" below. The whole
story is in the header of `usb_device.fs` and in `docs/words/usb_device.md`.

Interface numbers are allocated at boot, in order, to the classes the
boot selected, so leaving one out renumbers those after it rather than
leaving a gap, and the configuration descriptor is written at boot to
match.

Every class file is loaded whichever classes are selected, because
`#include` is resolved by the loader rather than by Forth and so cannot be
made conditional. An unselected class costs its code in flash but registers
nothing: no interface, no endpoints, no task.

That cost is deliberate. The alternative is a per-combination include list,
and the include list is the part worth not duplicating: there are 40 setup
files across these four combinations and the platforms they cover, each
including 57 files, and two combinations for the same platform differ by
three lines. Selecting with constants keeps that difference at three lines;
conditional includes would make each of the 40 a variant of a 57-line list
to be kept in step, which is where files like these drift apart. Flash is
the cheaper thing to spend.

The flash an unselected class costs has not been measured. Loading one
setup file with `usb-msc?` false and another with it true, then comparing
the flash remaining after each, would put a number on it, and if that
number turned out to matter the decision is worth revisiting for the
largest class rather than in general.

The setup files are:

| Setup file | Console | Default classes | Config descriptor |
| --- | --- | --- | --- |
| `setup_full_usb_all.fs` | USB | console, mass storage, NCM | 183 bytes, 5 interfaces |
| `setup_full_usb_ncm_msc.fs` | USB | console, mass storage, NCM | 183 bytes, 5 interfaces |
| `setup_full_ncm_only.fs` | serial | NCM | 94 bytes, 2 interfaces |
| `setup_full_usb_ncm.fs` | USB | console, NCM | 160 bytes, 4 interfaces |
| `setup_full_usb.fs` | USB | console, mass storage | 98 bytes, 3 interfaces |
| `setup_full_msc_only.fs` | serial | console, mass storage | 98 bytes, 3 interfaces |

With the class mix decided at boot, the only choice that still needs a
build is where the console lives, so two of these cover everything:
`setup_full_usb_all.fs` for a USB console (it is
`setup_full_usb_ncm_msc.fs` with a header documenting the flags) and
`setup_full_ncm_only.fs` for a serial one. The others remain as defaults
presets until the boot-time mechanism has been exercised on every
platform.

For first bring-up of the NCM code itself, still start with
`setup_full_ncm_only.fs`. One function, two interfaces and three
endpoints is the least there is to go wrong with, the console stays on
the line it was loaded over and cannot be taken down by what is under
test, and there is no empty drive for the host to poll.

### Endpoint allocation

Endpoint numbers are fixed per class, in that class's own file, rather than
allocated at registration. They do not move when a class is left out, so
the same number means the same thing in every build.

| EP | Direction | Type | Max packet | Class | Carries |
| --- | --- | --- | --- | --- | --- |
| 0 | in and out | control | 64 | core | setup and control transfers |
| 1 | in and out | bulk | 64 | CDC | console data |
| 2 | in and out | bulk | 64 | NCM | NTB transfer blocks, live only on alternate setting 1 |
| 3 | in | interrupt | 16 | CDC | serial state notifications |
| 4 | in and out | bulk | 64 | MSC | bulk-only transport |
| 5 | in | interrupt | 16 | NCM | NETWORK_CONNECTION and CONNECTION_SPEED_CHANGE, 16 ms interval |
| 6–15 | | | | free | `max-usb-endpoints` is 16 |

2 and 5 were left spare for a second CDC function that was never used, and
NCM has them now. Anything added later takes 6 upwards.

Interface numbers, unlike endpoints, *are* allocated in order to the
classes the boot selected, so they do move. CDC takes two, MSC one, NCM
two:

| Classes | CDC | MSC | NCM | Total |
| --- | --- | --- | --- | --- |
| console, mass storage | 0–1 | 2 | | 3 |
| console, NCM | 0–1 | | 2–3 | 4 |
| NCM | | | 0–1 | 2 |
| console, mass storage, NCM | 0–1 | 2 | 3–4 | 5 |

## A serial adapter is required

The kernel console is UART0 at 115200 baud on GP0 (TX) and GP1 (RX):
`src/rp2350/console.s` drives `UART0_BASE`, and `src/rp2350/hardware.s`
leaves only GP0 and GP1 off SIO function. The USB console does not exist
until the Forth layer has been loaded, so the load itself goes over UART.

For an NCM-only build the console stays there, which is the point: what is
under test cannot take the console down with it. On a build that has both,
`serial-console` and `usb-console` switch between them.

## Choice of platform

Use `rp2350`: two cores, and not the 16 MiB variant.

* `rp2350_1core` will not do. zeptoIP and its drivers run on core 1.
* `rp2350_16mib` is for boards with 16 MiB of flash, such as the Pimoroni
  Pico Plus 2, not for an RP2350A board such as the Tiny 2350.

## 1. Build the kernel

On Ubuntu the toolchain is:

```
sudo apt install binutils-arm-none-eabi make python3 python3-venv
```

Binutils is the whole of it. The root `Makefile` exports `arm-none-eabi-as`,
`arm-none-eabi-ld`, `arm-none-eabi-objcopy` and `arm-none-eabi-objdump`, and
the kernel is assembly, so no C compiler is involved.
`gcc-arm-none-eabi` will do instead, since it brings binutils with it.
python3 is wanted for `make_uf2.py`, and the venv module because the
scripts under `utils` create one.

```
make rp2350
```

The result is `obj/zeptoforth.rp2350.uf2`, at the top of the tree rather
than under `src/rp2350`: `src/rp2350/Makefile` sets `BASEDIR=../..` and puts
its output directory below that.

The kernel does not contain the USB stack, so a change to the Forth layer
does not change it. A prebuilt kernel of another version may still serve:
compare the `.s` sources of its tag against the tree being loaded, and if
they are identical the image is the one this tree would build. That is true
of 1.17.2.2 against the current tree, whose only difference is three lines
of `basic.fs`.

## 2. Flash the kernel

Hold BOOTSEL while connecting the board, then copy the UF2 to the mass
storage volume that appears. The board restarts into the bare kernel with
its console on UART.

It has to be the kernel image and nothing else. A `zeptoforth_full`,
`zeptoforth_full_usb` or similarly named release image already has the
Forth layer compiled into it, and the setup files rebuild that layer from
scratch and so expect nothing underneath but the kernel. Loading one over
an image that already has a Forth layer fails early, while compiling
`basic.fs`, with:

```
error ... loop variable not found
```

because `value.fs` replaces the kernel's `do`, `?do`, `loop`, `+loop`, `i`
and `j` with versions that keep the loop counter in the locals buffer, and
`basic.fs` has to be compiled against the kernel's. Reflash the kernel and
load again. Re-running a setup file on a board that has already had one
loaded fails the same way, for the same reason.

Confirm there is a prompt on the serial adapter at 115200 before going on.

## 3. Load the Forth layer

```
utils/codeload3.sh -B 115200 -p /dev/ttyUSB0 serial src/rp2350/forth/setup_full_ncm_only.fs
```

This compiles 57 files to flash and takes several minutes. `codeload3.sh`
creates its own python virtual environment on first run. Substitute another
setup file from the table above for a different set of classes; they all
load the same files and differ only in the selection constants.

This stage is where the USB stack is compiled, so it is where a fault in it
appears. The console output names the file being included when it throws:

| File | What it holds |
| --- | --- |
| `usb_core.fs` | hardware, endpoint 0, control transfers, class registry |
| `usb_class_cdc.fs` | the console |
| `usb_class_msc.fs` | mass storage |
| `usb_class_ncm.fs` | NCM |
| `usb_device.fs` | class selection, interface numbering, descriptor set |

## 4. Reboot and check the device

```
reboot
usb-device::usb-classes
usb-class-ncm::ncm-status
```

`usb-classes` confirms the boot selected what was intended before anything
else is read into the host's behaviour.

On an NCM-only build the console stays on the serial line, so the prompt
comes back where it was.

`ncm-status` reporting `link up: no` is correct at this stage: whether the
data interface is active is the host's decision, taken when it selects
alternate setting 1. What is worth checking here is that the MAC address
derived from the board's unique ID is a sensible locally administered
unicast address, and that the counters are zero.

## 5. Check what the host made of it

On Linux:

```
dmesg | tail -40
lsusb -v -d 0912:cccc
ip link
```

On an NCM-only build one function should enumerate, `cdc_ncm` should bind to
it, and a new interface should appear. `ncm-status` on the board should then
report `link up: yes`.

Linux is the better host to start with. `dmesg` says plainly what was made
of the descriptors, and there is no cached driver binding in the way. Each
class selection presents a different interface layout under the same vendor
and product ID, so a Windows machine that has already seen one of them may
hold a binding that stops a later one attaching; if that happens, either
remove the device in Device Manager with hidden devices shown, or give the
build its own product ID.

If the function does not bind, `lsusb -v` output is the place to look, as
it shows what the host parsed rather than what was intended.

## 6. Load the network layer

```
utils/codeload3.sh -B 115200 -p /dev/ttyUSB0 serial extra/rp_common/usb_ncm_http_ipv4_all.fs
```

## 7. Bring up addressing and the server

### Static addressing

A USB device does not serve DHCP, so unless the host runs a DHCP server on
this link both ends are configured by hand:

```
192 168 7 1 net-misc::make-ipv4-addr
255 255 255 0 net-misc::make-ipv4-addr
192 168 7 2 net-misc::make-ipv4-addr
192 168 7 2 net-misc::make-ipv4-addr
usb-ncm-net::init-static-ipv4
usb-ncm-http::start-http-server
```

Then on the host:

```
sudo ip addr add 192.168.7.2/24 dev usb0
sudo ip link set usb0 up
ping 192.168.7.1
curl http://192.168.7.1/time
```

A reply to the ping means ARP completed, which exercises the whole frame
path in both directions along with the MAC address as the stack reads it.
After that:

```
usb-class-ncm::ncm-status
usb-ncm-frame::usb-ncm-frame-status
```

Frames and bytes should be counted in both directions, with no malformed
blocks, no block overruns, no receive queue drops and no oversized frames.

### DHCP addressing

The board takes an address from the host, which has to be running a DHCP
server on the link. On Linux, NetworkManager's shared mode does that and
NATs to the upstream network at the same time; on Windows, internet
connection sharing; otherwise dnsmasq by hand.

The interface name follows the address in the `iMACAddress` string
descriptor, which the host takes for its own end of the link, so it is
`enx` followed by that address with no separators:

```
ip -o link show | grep enx
```

Configure the host end once, either way.

**Settings → Network.** The board appears as a second wired connection
while it is plugged in; its cog button opens the connection, where the
Details tab names the interface if it is not obvious which entry it is.

1. Settings → Network
2. the cog beside the board's wired entry
3. IPv4 tab
4. IPv4 Method: **Shared to other computers**
5. Apply, then switch the connection off and on

`nm-connection-editor` has the same setting, as Method in its IPv4
Settings tab, if Settings does not show the device.

**nmcli.** The same thing, substituting the name from the output above:

```
sudo nmcli connection add type ethernet ifname enxe6639857a346 \
    con-name usb-ncm ipv4.method shared
sudo nmcli connection up usb-ncm
```

Either way the result is a NetworkManager connection profile with
`ipv4.method` set to `shared`, so the checks below apply to both. The GUI
names the profile itself, usually "Wired connection 2", so ask the device
which profile it ended up on rather than assuming a name:

```
nmcli -f GENERAL.CONNECTION,IP4.ADDRESS device show enxe6639857a346
```

Shared mode puts the host at `10.42.0.1/24` and hands out the rest of that
subnet. Confirm before touching the board:

```
ip -4 addr show dev enxe6639857a346
```

Then on the board:

```
usb-ncm-net::init-dhcp-ipv4
```

which prints the lease it gets:

```
IPv4 address: 10.42.0.124
IPv4 netmask: 255.255.255.0
Gateway IPv4 address: 10.42.0.1
DNS server IPv4 address: 10.42.0.1
```

`discover-ipv4-addr` takes `dhcp-sema` with no timeout, so with nothing
answering it blocks the console indefinitely rather than failing. Set the
logging flag first if the exchange needs watching:

```
true to net-config::dhcp-log?
```

The five "Trying to confirm DHCP with ARP" lines are duplicate address
detection, `dhcp-arp-attempt-count` being 5. Silence is the pass
condition; a reply would send a DHCPDECLINE.

### Checking the lease

From the host, the lease as the server granted it, which is the one place
the board's MAC address and its address appear together:

```
cat /var/lib/NetworkManager/dnsmasq-enxe6639857a346.leases
```

The MAC there is the device's own, one greater in the last octet than the
advertised address the interface is named after. `journalctl -u
NetworkManager` carries the same exchange if the lease file is not where
this build keeps it.

Then that the two ends agree, and that frames pass:

```
ip neigh show dev enxe6639857a346
ping -c3 10.42.0.124
```

and on the board:

```
usb-ncm-net::print-ipv4-config
usb-ncm-net::print-link-status
```

Two things to expect. The address is not stable across changes to the
advertised MAC: a new device address is a new DHCP client and gets a new
lease, so take the address from what `init-dhcp-ipv4` prints rather than
from this document. And changing the advertised address changes the
interface name, which leaves any `nmcli` connection bound to the old
`ifname` inert — `nmcli connection modify usb-ncm connection.interface-name`
to the new one.

## Things that are not what they look like

**A definition compiled to flash is not in flash until `commit-flash`.**
Flash writes are buffered, and a reboot before the flush loses the
definition without a word of complaint: the next boot resolves the name
to whatever older definition exists, which for a class flag means the
selection silently stays as it was. End every compile-to-flash session
that a reboot will follow with `commit-flash`.

**A word in the saved mini-dictionary image cannot be shadowed across a
reboot.** On a full build, whose setup ends with
`mini-dict::save-flash-mini-dict`, a flash-compiled redefinition of a
word that existed at the save wins every lookup until the reboot and none
after it — the console itself then shows the old value, so it looks like
lost flash and is not. Words first defined after the save shadow
correctly. `UPSTREAM_NOTES.md` item 17 has the mechanism and a
reproduction. The class flags are immune twice over: their `use-` names
are not in the image, and `init-usb` looks them up with `find-all-dict`,
a linear walk the mini-dictionary never touches — but the same cannot be
assumed for any other word a bring-up redefines.

**RAM survives a warm reboot.** Anything in a flash-compiled `buffer:` or
`variable` keeps its previous contents across `reboot`, so bring-up state
has to be cleared explicitly rather than assumed zero. This has produced a
hard fault in `disable-usb-endpoint` from stale endpoint profiles, and a
reading of no free endpoints from an interface that had not been rebuilt in
that boot. `net-up?` is cleared both at load and from an `initializer` for
this reason, and `usb-ncm-net::print-link-status` reports it.

**The interface cannot be rebuilt under a running server.**
`init-usb-ncm-net` calls `init-object` on the interface, which resets its
endpoint array; a server task still waiting on an endpoint is left holding
one that no longer exists. Going from `init-static-ipv4` to
`init-dhcp-ipv4` without a reboot was enough to do it, so it now raises
`x-usb-ncm-net-already-up` instead.

**net-http needs the interface built without the endpoint process.** Its
server tasks call `wait-ready-endpoint` themselves; the endpoint process
loops on `get-ready-endpoint`, which dequeues, and takes ready endpoints
before those tasks see `endpoint-enqueued?` go true. The symptom is a
connection that is accepted, reaches `TCP_ESTABLISHED` and is never served,
while `task::dump-tasks` shows the `http` tasks parked indefinitely and a
capture shows a bare ACK retransmitted every 811 ms. `init-usb-ncm-net`
uses `init-net-no-handler`; `init-usb-ncm-net-with-handler` is there for
code that registers an endpoint handler instead.

**A RST on the server port usually means the endpoints are gone, not that
the port is closed.** `http-main` waits with `no-timeout` while
`http-start-set?` is false, and that flag is only set once the task has
woken with the endpoint at `TCP_SYN_RECEIVED`, `TCP_ESTABLISHED` or
`TCP_CLOSE_WAIT`. A connection that goes quiet after that, a half-open
one included, is bounded by `close-delay` and is reaped. An endpoint
whose task never woke at all is not. `net-config::max-endpoints` is 8 and
`http-server-count` is 7, so seven of those leave nothing listening and
every later SYN is answered by `send-ipv4-rst-for-syn-packet`.
`init-http-state` stores a null endpoint and carries on when a listen
fails, so the server still reports itself started. To see the real state:

```
usb-ncm-net::init-dhcp-ipv4
usb-ncm-probe::learn-endpoints        \ while they are all still free
usb-ncm-probe::dump-endpoints
```

from `extra/rp_common/diagnostics/usb_ncm_endpoint_probe.fs`, loaded after
the net layer. Seven endpoints reading `state 1 port 80` after
`start-http-server` is the healthy case.

Three upstream defects met along the way are written up in
`UPSTREAM_NOTES.md`, items 1 to 3: the RST above sent without its ACK flag
and with a random sequence number, so hosts discarded it; an endpoint left
in `TCP_SYN_RECEIVED` never being reaped, which three unanswered SYNs
could use to disable what was then a three-task server until reboot; and
a failed listen in `init-http-state` being silent, so a server reports
itself started with nothing listening. Upstream 787b11f6 fixed the first
two and is merged here; the third is still silent.

## Recovery

While the console still answers, `usb-core::usb-orderly-detach` takes the
device off the bus tidily and `usb-core::usb-detach-reboot` does the same
and restarts, which clears most states a USB experiment can reach; a
plain `reboot` runs the same class detach hooks on its way down.

For everything else: hold BOOTSEL and flash the kernel UF2 again. Nothing
survives that, so the board cannot be left in a state that needs anything
else.

## Saving the result

Once a build is working, dumping it to a flashable image avoids repeating
steps 2 and 3:

```
utils/make_uf2_image.sh <version> rp2350 /dev/ttyUSB0 full_ncm_only
```
