# Serving HTTP over the USB NCM link

`net_tools/http_server.fs` is device-independent: it takes a port and a
zeptoIP interface and is the same code whichever device carries the frames.
Nothing in it was changed for NCM. This covers using it once the link is
up; `BRINGING_UP_USB_NCM.md` covers getting there.

Only `/time` is served by default, by `http_server_time.fs`, which is
included as the worked example. Everything below it is how to add your own.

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
three, each holding its own listening endpoint. That is also the limit on
concurrent connections.

## A handler

A handler is a word taking and returning nothing. `serve-page` wraps it in
`with-output` and `with-input`, so ordinary Forth output words write the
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

It is not a way to serve the documentation as a browsable site: 41 of those
names are too long for 8.3, and `fat32.fs` resolves 8.3 only. See **Long
file names do not resolve** below before expecting links to work.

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
    src/rp2350_16mib/forth/setup_full_usb_ncm_msc.fs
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

**6. Give the drive a medium.** Nothing does this for you: `init-usb`
passes `usb-msc-blocks!` the result of
`[ defined? usb-msc-blocks [if] usb-msc-blocks [else] 0 [then] ]`, and no
word of that name exists in the tree, so the host sees a drive with no
medium. Block zero is write-protected by `<blocks>`'s `new`, and block zero
is the MBR the filesystem needs, so enable writes before handing the object
over:

```forth
oo import
blk import
<blocks> class-size buffer: msc-blk
<blocks> msc-blk init-object
true msc-blk write-blk-block-zero!
msc-blk usb-class-msc::usb-msc-blocks!
```

These compile to RAM and so are lost on the next reboot. The medium also
appears after the host has already enumerated the drive, so the host needs
to re-poll — `sudo partprobe`, or unplug and replug.

**7. Format and populate from the host.** `lsblk` to find it, an MBR with a
FAT32 partition in slot 0, copy the tree in, then eject.

**8. Serve it:**

```forth
usb-ncm-net::init-dhcp-ipv4
usb-ncm-files::start-file-server
```

Then `http://<address>/` gives a directory listing, and files are reachable
by their 8.3 names — see below.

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

### Long file names do not resolve

`fat32.fs` reads 8.3 names only, so the documentation tree cannot be
browsed as a site. Every file is reachable, but by its short alias:

```
curl http://<address>/INDEX~1.HTM      \ works
curl http://<address>/index.html       \ 404
```

`index.html` has a four-character extension and so cannot be an 8.3 name at
all; the host stores it as a long name with `INDEX~1.HTM` as the alias, and
every `.html` file is in the same position. Directory listings are
self-consistent, since they emit the short names and link to them, so the
tree can be walked by hand. The site's own references — `index.html`,
`_static/basic.css`, `searchindex.js` — all miss.

The long names are genuinely on the disk: the host writes proper LFN entry
chains and reads them back, so nothing is wrong with the filesystem and no
re-copying would be needed if the reader gained support. The gap is in the
reader. `file-name@` returns `short-file-name` and `short-file-ext`, there
is no long-name accessor on an entry, and the LFN words in `fat32.fs`
(`entry-lfn?`, `entry-lfn-end?`, `remove-lfn`) appear only in the deletion
paths, clearing orphaned LFN entries when a file is removed. `open-file`
validates characters and then compares upcased against the short name.

So this tree exercises mass storage, FAT32 and the file server, and is not
a way to serve the documentation. For a site whose links work, keep every
name within 8.3.

### One change this needed

`http_server_files.fs` served every file as `s" text/text"`, which is not a
registered media type. A browser refuses a stylesheet or a script that does
not arrive as `text/css` or a JavaScript type, so pages rendered unstyled
with broken images. It now maps the extension to a content type and falls
back to `application/octet-stream`. The comparison is case-insensitive,
which matters here because the filesystem upcases names: `.HTM` has to
match `htm`.

`max-file-name-len` is also now 64 rather than 12. That only widens the
buffer the directory lister reads into, and since the names it receives are
8.3 regardless, it changes nothing until the reader understands long names.

### Watch for

Nothing arbitrates between the host writing blocks over mass storage and
the file server reading them. Eject the drive on the host before serving;
that sends SYNCHRONIZE CACHE, which `usb_class_msc.fs` answers with
`blks flush-blocks`, so ejecting is sufficient.

`init-fs` reads the MBR and the FAT32 partition in slot 0, so it raises on
an unformatted drive rather than reporting anything friendlier.

`serve-dir` emits `<li><a href="X">X</li>` with no closing `</a>`. Browsers
recover; it is still wrong.

## Limits worth knowing

Three concurrent connections, as above. A fourth is not queued: with all
three endpoints in `TCP_ESTABLISHED` there is nothing in `TCP_LISTEN`, so
the SYN is answered by `send-ipv4-rst-for-packet` — and by the defect in
`UPSTREAM_NOTES.md` that RST is discarded by the client, which sees a
connection timeout rather than a refusal. A browser issuing several
parallel requests can reach this on its own.

Of the four endpoints `net-config::max-endpoints` allows, the server takes
three, leaving one for everything else on the interface — a DNS lookup or
an outgoing connection from your own code shares that one.

An endpoint left in `TCP_SYN_RECEIVED` is never reaped, so three peers that
send a SYN and never complete the handshake will leave nothing listening
until a reboot, and with the RST defect described in `UPSTREAM_NOTES.md`
the port will not even report itself closed. `usb-ncm-probe::dump-endpoints`
from `net_tools/usb_ncm_endpoint_probe.fs` shows the state of each endpoint;
three at `state 1 port 80` is healthy.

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
the filesystem back, directory listings served, and a file fetched by its
8.3 name. That is mass storage, FAT32, NCM and HTTP working together, and
the first exercise of the three-class descriptor set. Long names do not
resolve, as above.

The handlers shown earlier are illustrative and have not been run on
hardware. The console handlers have not been exercised over NCM at all,
though nothing in them is device-dependent.
