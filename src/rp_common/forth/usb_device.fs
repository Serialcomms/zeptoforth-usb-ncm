\ Copyright (c) 2023-2025 Travis Bemann
\ Copyright (c) 2024-2026 Serialcomms (GitHub)
\ Copyright (c) 2025 Paul Koning
\ Copyright (c) 2026 Yaroslav Salnikov
\
\ Permission is hereby granted, free of charge, to any person obtaining a copy
\ of this software and associated documentation files (the "Software"), to deal
\ in the Software without restriction, including without limitation the rights
\ to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
\ copies of the Software, and to permit persons to whom the Software is
\ furnished to do so, subject to the following conditions:
\
\ The above copyright notice and this permission notice shall be included in
\ all copies or substantial portions of the Software.
\
\ THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
\ IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
\ FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
\ AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
\ LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
\ OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
\ SOFTWARE.

\ The composite USB device this build presents.
\
\ This is the only file that knows which classes are present.  A setup file
\ selects them by defining any of usb-cdc?, usb-msc? and usb-ncm? before
\ including this file; whatever it leaves undefined takes the default
\ below, which is the console and mass storage, as the builds have always
\ been. For example, for a network interface and nothing else:
\
\   false constant usb-console?
\   false constant usb-cdc?
\   false constant usb-msc?
\   true  constant usb-ncm?
\
\ Interface numbers are allocated here, in order, to the classes that are
\ present, so leaving one out renumbers those after it rather than leaving
\ a gap. The configuration descriptor is assembled from each present
\ class's own descriptor fragment. Endpoint numbers are chosen by the class
\ files themselves, and a class that is not registered claims none.
\
\ Every class file is loaded whichever classes are selected, because
\ #include is resolved by the loader rather than by Forth and so cannot be
\ made conditional. An unselected class therefore costs its code in flash
\ but registers nothing: no interface, no endpoints, no task, nothing run.
\
\ Requires usb_core.fs and the class files it names below.

\ ------------------------------------------------------------------
\ Class selection
\ ------------------------------------------------------------------

defined? usb-cdc? not [if] true  constant usb-cdc? [then]
defined? usb-msc? not [if] true  constant usb-msc? [then]
defined? usb-ncm? not [if] false constant usb-ncm? [then]

0

usb-console? usb-cdc? not and [if]
  ." 'usb-cdc?' must be true to carry a USB console" cr
  1+
[then]

usb-cdc? usb-msc? or usb-ncm? or not [if]
  ." at least one USB class must be selected" cr
  1+
[then]

0> [if]
  usb-class-selection-invalid
[then]

begin-module usb-device

  usb-core import
  usb-constants import
  usb-class-cdc import
  usb-class-msc import
  usb-class-ncm import

  \ ------------------------------------------------------------------
  \ Interface numbering
  \ ------------------------------------------------------------------

  \ Each class takes its interfaces after the one before it, and a class
  \ that is absent takes none, so its first-interface constant lands on the
  \ next class's and goes unused.  CDC takes two, MSC one, NCM two.
  \
  \ Endpoint numbers are not allocated here.  Each class fixes its own in
  \ its own file, so they do not move when a class is left out:
  \
  \   0  control, both directions      core
  \   1  bulk, both directions         CDC   console data
  \   2  bulk, both directions         NCM   NTB blocks, alt setting 1 only
  \   3  interrupt in                  CDC   serial state
  \   4  bulk, both directions         MSC   bulk-only transport
  \   5  interrupt in                  NCM   link and speed notifications
  \
  \ 2 and 5 were spare for a second CDC that was never used.  max-usb-
  \ endpoints is 16, so anything added later takes 6 upwards.  The table in
  \ BRINGING_UP_USB_NCM.md carries the packet sizes as well.
  0 constant cdc-first-interface
  cdc-first-interface usb-cdc? [if] cdc-interface-count [else] 0 [then] +
    constant msc-first-interface
  msc-first-interface usb-msc? [if] msc-interface-count [else] 0 [then] +
    constant ncm-first-interface
  ncm-first-interface usb-ncm? [if] ncm-interface-count [else] 0 [then] +
    constant usb-interface-count

  \ ------------------------------------------------------------------
  \ String descriptors
  \ ------------------------------------------------------------------

  : usb-string-1 ( -- addr ) c" zeptoforth" ;
  : usb-string-2 ( -- addr ) c" zeptoforth CDC Console" ;

  \ The index the NCM Ethernet functional descriptor points at for the MAC
  \ address, after the manufacturer, product and serial number
  4 constant ncm-mac-string-index

  \ The string at each index of 1 or more, or zero where there is none.
  \ Index 0 is the language ID, which the core answers itself.
  \ usb-string-3 is the serial number the core generates from the board's
  \ unique ID, and ncm-mac-string is the MAC address.
  : device-string-xt@ { index -- xt | 0 }
    0 { xt }
    index case
      1 of ['] usb-string-1 to xt endof
      2 of ['] usb-string-2 to xt endof
      3 of ['] usb-string-3 to xt endof
      [ usb-ncm? ] [if]
        ncm-mac-string-index of ['] ncm-mac-string to xt endof
      [then]
    endcase
    xt
  ;

  \ ------------------------------------------------------------------
  \ Device descriptor
  \ ------------------------------------------------------------------

  \ USB Standard Device Descriptor - 18 bytes
  create device-data
  USB_DT_DEVICE :desc
  \ USB_VERSION_BCD
  $00 c, $02 c,
  \ USB_MISC_IAD_DEVICE (IAD = Interface Association Device)
  $EF c, $02 c, $01 c,
  \ USB_EP0_MAX
  $40 c,

  \ https://github.com/pidcodes/pidcodes.github.com/pull/1024
  \ USB_VENDOR_ID
  $09 c, $12 c,
  \ USB_PRODUCT_ID
  $CC c, $CC c,

  \ USB_PRODUCT_BCD
  $00 c, $02 c,
  \ STRING_MANUFACTURER
  $01 c,
  \ STRING_PRODUCT
  $02 c,
  \ STRING_SERIAL
  $03 c,
  \ CONFIGURATIONS
  $01 c,
  ;desc4

  \ ------------------------------------------------------------------
  \ Configuration descriptor
  \ ------------------------------------------------------------------

  \ The configuration descriptor header, followed by each present class's
  \ own interface and endpoint descriptors in interface number order.
  create config-data
  \ Configuration Descriptor: wTotalLength is patched in below
  USB_DT_CONFIG :desc 2 allot usb-interface-count c, $01 c, $00 c,
    $80 c, $FA c, ;desc
  usb-cdc? [if] cdc-first-interface cdc-config-descriptors [then]
  usb-msc? [if] msc-first-interface msc-config-descriptors [then]
  usb-ncm? [if] ncm-first-interface ncm-mac-string-index
    ncm-config-descriptors [then]

  here config-data - cell align, constant config-data-size
  config-data-size config-data 2 + hcurrent!

  \ ------------------------------------------------------------------
  \ Bring-up
  \ ------------------------------------------------------------------

  \ Register this device's class drivers and descriptors, then start USB.
  \ The selection constants are bracketed so that they are executed while
  \ this is being compiled: inside a definition a constant is compiled
  \ rather than run, and [if] takes its flag as it is compiled.
  : init-usb ( -- )
    init-usb-class-registry
    [ usb-cdc? ] [if] cdc-first-interface register-cdc-class [then]
    [ usb-msc? ] [if] msc-first-interface register-msc-class [then]
    [ usb-ncm? ] [if] ncm-first-interface register-ncm-class [then]
    device-data config-data config-data-size
    ['] device-string-xt@ usb-descriptors!
    init-usb-core
  ;

end-module
