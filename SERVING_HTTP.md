# Serving HTTP over the USB NCM link

`net_tools/http_server.fs` is device-independent: it takes a port and a
zeptoIP interface and is the same code whichever device carries the frames.
Nothing in it was changed for NCM. This covers using it once the link is
up; `BRINGING_UP_USB_NCM.md` covers getting there.

Only `/time` is served by default, by `http_server_time.fs`, which is
included as the worked example. Everything below it is how to add your own.

As of 15 December 2026 `http_server.fs` is upstream's file unchanged, at
upstream's sizes: a 512 byte output buffer and task stacks of 512 and
1024 bytes for each server task. The larger sizes tried here earlier
(4096, and 1024 and 2048) made pages load in fewer round trips, at 28 KiB
more RAM across seven tasks. 472 of the 512 bytes of data stack were once
seen in use serving the documentation tree, so `task::dump-tasks` is
worth a look under load.

## Starting it

The network layer must be built without the endpoint process, which
`init-static-ipv4` and `init-dhcp-ipv4` do. Then:

```forth
usb-ncm-net::init-dhcp-ipv4
usb-ncm-http::start-http-server
```

`start-http-server` registers `/time` and calls `start-server`, which is
`80 my-interface @ net-http::start-server`. To serve a different port, call
`start-server` directly:

```forth
net-http import
8080 usb-ncm-net::my-interface @ start-server
```

`start-server` spawns `net-config::max-endpoints 1- 1 max` tasks, which is
seven, each holding its own listening endpoint. That is also the limit on
concurrent connections.

## A handler

A handler is a word taking and returning nothing. `serve-page` wraps it in
`with-output-and-type` and `with-input`, so ordinary Forth output words write the
response body and `key` reads the request body. That is why a handler looks
like it is merely printing.

Emit a status line and headers first, with `http-ok.` and a content type,
then the body:

```forth
begin-module my-pages

  net-http import

  : serve-hello ( -- )
    s" text/plain" http-ok.
    ." hello from zeptoforth" cr
  ;

  : init-my-pages ( -- )
    ['] serve-hello s" /hello" register-fixed-uri
  ;

end-module
```

Then `my-pages::init-my-pages` before or after `start-server`; registration
only builds a list and does not need the server running.

## Registering URIs

| Word | Matches |
| --- | --- |
| `register-fixed-uri ( xt addr bytes -- )` | that URI exactly |
| `register-prefix-uri ( xt addr bytes -- )` | any URI starting with it |
| `register-uri-matcher ( klass addr -- )` | whatever a matcher class of yours decides |

Two things follow from how the list is built. `register-uri-matcher` pushes
onto the front and `serve-page` walks from the front, so **the most
recently registered matcher wins** — a prefix registered later shadows a
fixed URI registered earlier. And both registration words `allot` from the
dictionary for the stored URI and the matcher, so registrations are
permanent for the session; there is no unregister.

A URI that matches nothing gets `serve-invalid`, which is a 404. With only
`/time` registered a request for `/` is a 404, and that is correct rather
than a fault.

## Inside a handler

Request:

| Word | Gives |
| --- | --- |
| `http-method@ ( -- method )` | `method-get`, `method-head`, `method-post`, `method-put`, `method-delete`, `method-connect`, `method-options`, `method-trace`, or `method-not-set` |
| `http-uri@ ( -- addr bytes )` | the URI as requested, with anything from `?` onwards already removed |
| `http-closing? ( -- closing? )` | the peer has half-closed |
| `http-endpoint@`, `http-interface@` | the underlying zeptoIP objects |
| `url-decode ( addr bytes dest-addr dest-bytes -- dest-addr' bytes' valid? )` | percent-decoding, into a buffer you supply |

Response:

| Word | Status | Emits |
| --- | --- | --- |
| `http-ok. ( D: content-type -- )` | 200 | status and headers only — you write the body |
| `http-invalid. ( -- )` | 404 | a complete page; add nothing after it |
| `http-method-not-allowed. ( -- )` | 405 | a complete page |
| `http-corrupt. ( -- )` | 400 | a complete page |

So `http-ok.` is the only one you follow with output. `http-protocol.` and
`http-header-fields.` are the pieces, for a status this set does not cover.

Body out with `emit`, `type`, `."`, `cr`, `.` and the rest. Body in with
`key` and `key?`, for a POST or PUT; `key` returns 0 once the peer has
half-closed, which is how the end of the body presents itself here —
`Content-Length` is not consulted.

Rejecting a method, and using the URI:

```forth
  : serve-echo ( -- )
    http-method@ method-get <> if http-method-not-allowed. exit then
    s" text/plain" http-ok.
    ." you asked for " http-uri@ type cr
  ;

  ['] serve-echo s" /echo/" register-prefix-uri
```

## What comes with it

Other handlers in `net_tools/`, all registered the same way:

| File | Serves |
| --- | --- |
| `http_server_time.fs` | `/time`, the date and time, refreshing every second |
| `http_server_files.fs` | files from a FAT32 filesystem |
| `http_server_console_in.fs`, `http_server_console_out.fs` | the Forth console over HTTP |
| `http_server_led.fs` | the on-board LED — **Pico W only**, its LED being on the CYW43 |

`http_server_led.fs` is the only one of these that is device-specific. The
others have no dependency on the frame device.

## Serving the documentation tree

`html/` in this repository is the Sphinx build of the zeptoforth
documentation — 101 HTML files, 8 scripts, 4 stylesheets, 5 images, nested
three deep — and exercises mass storage, FAT32 and the file server with
real content rather than one generated page.

41 of those names do not fit 8.3, so serving it as a browsable site needs
long file names, which `fat32.fs` now reads and the server resolves. See
**Long file names** below for how, and for the one restriction that
remains.

Served from the board's own flash, through `block.fs` and FAT32. The build
has all three USB classes, so the block store the file server reads is the
same one mass storage presents: the host writes the files, the board serves
them.

**1. Build and flash the kernel.** On a 16 MiB board the whole tree fits:

```
make rp2350_16mib
```

That lands `obj/zeptoforth.rp2350_16mib.uf2` at the top of the tree. Hold
BOOTSEL and copy it across.

**2. Load the Forth layer over UART**, the kernel console being UART0:

```
utils/codeload3.sh -B 115200 -p /dev/ttyUSB0 serial \
    src/rp2350_16mib/forth/setup_full_usb_all.fs
```

**3. Reboot.** This setup sets `usb-console?` true, so `init-usb-console`
runs from the init chain and moves the console to USB CDC. **Everything
from here is on `/dev/ttyACM0`**, not `/dev/ttyUSB0`.

**4. Load the net and file-server layer**, now over the USB console:

```
utils/codeload3.sh -B 115200 -p /dev/ttyACM0 serial \
    extra/rp_common/usb_ncm_files_ipv4_all.fs
```

**5. Reboot again.** `init-prng` only runs from the init chain, and
zeptoIP's DHCP needs it.

**6. The drive's medium is handed over for you.** The file-server layer
ends with `initializer init-msc-medium` (`usb_ncm_files_ipv4.fs`), which
builds a `<blocks>` object over the flash block store, enables writes to
block zero — the MBR the host's formatting must lay down, which
`<blocks>`'s `new` otherwise write-protects — and passes it to
`usb-class-msc::usb-msc-blocks!`. An initializer runs before the device
attaches, so the drive enumerates with its medium already present: no
re-polling, no `partprobe`, and the drive appears as promptly as a memory
stick. Only a setup serving mass storage without this file loaded needs
to do the hand-over itself; `usb::set-usb-blocks` is the word for it.

**7. Format from the board, populate from the host.** On the board:

```
usb-ncm-files::format-site-medium
```

writes the MBR, one FAT32 partition filling the store, and the
filesystem, and tells the host the medium changed. Formatting from the
board ends the dependence on what the host's tools choose for a small
volume — FAT16 or FAT12 by default, which `fat32.fs` answers with
`FAT32 version not supported`. It is refused once the filesystem view
has been built, so format before serving, or reboot first.

Formatting from the host still works as the fallback, but FAT32 must be
forced: `sudo mkfs.vfat -F 32 /dev/sdX1` on a partition made with
`parted ... mkpart primary fat32`, and the
`Not enough clusters for a 32 bit FAT!` warning is expected and benign.

Then populate: mount the drive on the host, copy the tree in, `sync`,
eject — and leave the board alone for ten seconds. The host's eject flushes its own cache to the device, and the
board flushes its block cache to flash on the eject's START STOP UNIT,
on a timer, and at an orderly detach or `reboot`; a reset or power cycle
that races those can lose part of the write-back. The telltale of a partial loss is a file that lists but whose
content is wrong: the board serves stale bytes from the old cluster
contents (`fat32.fs` reads a small file's first cluster straight from the
directory entry), while the host refuses the same file with
`FAT-fs: invalid cluster chain` in `dmesg`. To prove the data is in flash
before trusting it: reboot the board, remount the drive, and read a file
back — a good read through fresh caches on both sides settles it. Then
eject again and serve.

**8. Serve it:**

```forth
usb-ncm-net::init-dhcp-ipv4
usb-ncm-files::start-file-server
```

Then `http://<address>/` gives a directory listing, and files are reachable
by their long names or their 8.3 aliases — see **Long file names** below.

### How much fits

`block.fs` takes the flash above `QUADSPI_Hidden_Size`, in 64 KiB sectors
of 63 usable 1 KiB blocks, one block per sector going to the sector map:

`<blocks>` presents 512-byte logical blocks onto those, two to one, and
that is the size mass storage reports — standard, so no host has trouble
with it. One sector goes to overhead, `new` using `sector-count 1-`:

| Build | Flash | Block store | 512-byte blocks | Usable |
| --- | --- | --- | --- | --- |
| `rp2350` | 4 MiB | 2 MiB | 3906 | 1.91 MiB |
| `rp2350_16mib` | 16 MiB | 14 MiB | 28098 | 13.72 MiB |

The servable tree is **3.09 MiB**, excluding `.doctrees` (5.6 MiB of Sphinx
build cache) and `_sources` (844 KiB of reStructuredText), neither of which
a browser needs. On a 16 MiB board that leaves over 10 MiB spare, so copy
the tree as it stands; `_sources` would fit too if the `show source` links
are wanted.

A 4 MiB board holds roughly two-thirds of it. To trim for one, `words/` is
1.97 MiB across 72 files and is the only directory worth cutting into;
everything else together — `index.html`, `genindex.html`, `_static/`,
`extra/`, `other/` — is about 0.9 MiB. Dropping `searchindex.js` (197 KiB)
and `search.html` costs only the search page, which is client-side and
would otherwise work.

### Directories and caching

A request for a directory is answered with that directory's `index.html`
where it has one, and with a generated listing where it does not, so the
site's front page is at `http://<address>/`.

Files are served with `Cache-Control: max-age=` set from
`file-cache-seconds`, 600 at load. The tree's pages share their
stylesheets and scripts, and without the header a browser fetches all of
them again for every page. The server sends nothing a browser could use
to ask whether a file has changed, so after replacing files over mass
storage either force a reload in the browser or shorten the time first;
zero sends no header:

```
0 to net-http-files::file-cache-seconds
```

Generated listings carry no caching header.

### Long file names

`index.html` has a four-character extension and so cannot be an 8.3 name at
all; the host stores it as a long name with `INDEX~1.HTM` as the alias, and
every `.html` file is in the same position. Serving the tree therefore
needs the reader to understand LFN entries, and it now does, in two layers:

- `fat32.fs`: a long name is not held in the entry it belongs to but in the
  entries immediately before it, in reverse order, which is why reading
  forward one entry at a time never saw it. `read-dir` now collects those
  entries as it skips them and settles the chain against the short entry
  that terminates it, checking the sequence runs down to one and that the
  checksum the chain carries matches the short name. A new method
  `dir-long-name@` returns the result, or zero bytes where an entry has
  none. This is additive — `file-name@`, `open-file` and path resolution
  are unchanged and still speak 8.3.

- `http_server_files.fs`: when the leaf of a request path is not a
  plausible short name, `resolve-leaf-name` scans the parent directory
  comparing the request against each entry's long name, case-insensitively,
  and substitutes the entry's 8.3 alias on a match — which `open-file` and
  `open-dir` then accept as before. Directory listings emit the long name
  where an entry has one, so the name shown is the name linked.

```
curl http://<address>/index.html       \ resolves to INDEX~1.HTM, serves
curl http://<address>/INDEX~1.HTM      \ the alias still works too
```

The restriction that remains: only the leaf resolves. The directories on
the way to it go through `fat32.fs` path resolution, which is 8.3 only, so
every directory name must fit 8.3. The documentation tree's all do —
`words`, `_static`, `extra`, `other` — which is why it browses whole; a
tree with a long directory name would 404 below that directory.

### One change this needed

`http_server_files.fs` served every file as `s" text/text"`, which is not a
registered media type. A browser refuses a stylesheet or a script that does
not arrive as `text/css` or a JavaScript type, so pages rendered unstyled
with broken images. It now maps the extension to a content type and falls
back to `application/octet-stream`. The comparison is case-insensitive,
which matters here because the filesystem upcases names: `.HTM` has to
match `htm`.

`max-file-name-len` is also now 64 rather than 12, widening the buffer the
directory lister reads into — which matters now that the names it receives
can be long ones.

### Watch for

Nothing arbitrates between the host writing blocks over mass storage and
the file server reading them, so the two must not happen at once. Eject
the drive on the host before serving; that sends START STOP UNIT, which
`usb_class_msc.fs` answers by writing back and then withdrawing the
medium, so the host sees an empty drive until
`usb-class-msc::msc-insert`, or until the board is reset or plugged in
again. `usb-class-msc::msc-eject` does the same from the board. For a guard the host
cannot forget, `true usb-class-msc::msc-write-protect!` before serving
makes the medium read-only at the device, with writes refused and the
mode sense saying so; release it, let the host edit, and rebuild the
filesystem view before serving again. Protect only after the eject has
finished: a drive still mounted when protection lands has housekeeping
writes of its own in flight (Linux keeps a dirty flag in the FAT), and
they fail noisily as Data Protect errors in the host's log.

`init-fs` reads the MBR and the FAT32 partition in slot 0, so it raises on
an unformatted drive rather than reporting anything friendlier.

## Limits worth knowing

Seven concurrent connections, as above. An eighth is not queued: with all
seven endpoints in `TCP_ESTABLISHED` there is nothing in `TCP_LISTEN`, so
the SYN is answered with RST and ACK by `send-ipv4-rst-for-syn-packet`
and the client sees a refusal. A browser opens up to six
connections to one host as soon as it has a page's HTML, and does not
retry a stylesheet or script whose connection failed: with
`max-endpoints` at four, and so three server tasks, pages rendered
without their stylesheets, which is why it is eight.

Of the eight endpoints `net-config::max-endpoints` allows, the server takes
seven, leaving one for everything else on the interface — a DNS lookup or
an outgoing connection from your own code shares that one.

An endpoint left in `TCP_SYN_RECEIVED` is reaped after `close-delay`, five
seconds, so seven peers that send a SYN and never complete the handshake
leave nothing listening for that long. `usb-ncm-probe::dump-endpoints`
from `diagnostics/usb_ncm_endpoint_probe.fs` shows the state of each endpoint;
seven at `state 1 port 80` is healthy.

`http-buffer-size` bounds the request headers the server will accept, and
`uri-buffer-size` the URI; both are in `http_server.fs`. A request past
either is truncated rather than rejected.

The response is written straight to the endpoint as the handler emits it,
so there is no content length and nothing can be retracted once emitted:
decide the status before the first `."`.

## Tested

`/time` over NCM, by `curl` and by a browser, with static and DHCP
addressing.

The file server, on a 16 MiB board with all three USB classes: the host
formatted and populated the block store over mass storage, the board read
the filesystem back, directory listings served, and files fetched by both
their 8.3 and long names. That is mass storage, FAT32, NCM and HTTP working
together, and the first exercise of the three-class descriptor set. The
full documentation tree has since been served as a browsable site.

The handlers shown earlier are illustrative and have not been run on
hardware. The console handlers have not been exercised over NCM at all,
though nothing in them is device-dependent.
