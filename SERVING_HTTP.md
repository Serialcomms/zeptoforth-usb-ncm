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
documentation, and makes a far better exercise of the server than one
generated page: 101 HTML files, 8 scripts, 4 stylesheets, 5 images, nested
three deep, with 41 names too long for 8.3.

Served from the board's own flash, through `block.fs` and FAT32. On a
16 MiB board the whole tree fits, so build for that platform:

```
make rp2350_16mib
```

which lands `obj/zeptoforth.rp2350_16mib.uf2` at the top of the tree, then
after flashing the kernel:

```
utils/codeload3.sh -B 115200 -p /dev/ttyUSB0 serial \
    src/rp2350_16mib/forth/setup_full_usb_ncm_msc.fs
```

That build has all three USB classes, so the same block store the file
server reads is the drive mass storage presents. Format and populate it
from the host, eject it, then:

```forth
usb-ncm-net::init-dhcp-ipv4
usb-ncm-files::start-file-server
```

after loading `extra/rp_common/usb_ncm_files_ipv4_all.fs`. The site is then
at `http://<address>/`, with directory listings where there is no
`index.html`.

### How much fits

`block.fs` takes the flash above `QUADSPI_Hidden_Size`, in 64 KiB sectors
of 63 usable 1 KiB blocks, one block per sector going to the sector map:

| Build | Flash | Block store | Blocks | Usable |
| --- | --- | --- | --- | --- |
| `rp2350` | 4 MiB | 2 MiB | 2016 | 1.97 MiB |
| `rp2350_16mib` | 16 MiB | 14 MiB | 14112 | 13.8 MiB |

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

### Two changes this needed

`http_server_files.fs` served every file as `s" text/text"`, which is not a
registered media type. A browser refuses a stylesheet or a script that does
not arrive as `text/css` or a JavaScript type, so the site rendered
unstyled with broken images. It now maps the extension to a content type
and falls back to `application/octet-stream`.

`max-file-name-len` was 12, which is 8.3. `fat32.fs` supports long names —
the 12 was only the buffer the directory lister reads into — so it is now
64. Below that, 41 of the files in this tree would have listed truncated.

### Watch for

Nothing arbitrates between the host writing blocks over mass storage and
the file server reading them. Eject the drive on the host before serving.

`block.fs` has a 1 KiB block size, which mass storage reports as the
logical block size. That is legal but unusual; whether a given host is
happy formatting and mounting it is worth establishing before copying 3 MiB
onto it.

`init-fs` reads the MBR and the FAT32 partition in slot 0, so it raises on
an unformatted drive rather than reporting anything friendlier.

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
addressing. The handlers shown above are illustrative and have not been run
on hardware. `http_server_files.fs` and the console handlers have not been
exercised over NCM at all, though nothing in them is device-dependent.
