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

\ The composite USB device zeptoforth presents: a CDC/ACM console, a mass
\ storage interface and a CDC-NCM network interface.
\
\ This is the only file that knows which classes are present.  It allocates
\ interface numbers and string descriptor indices, assembles the
\ configuration descriptor from each class's own descriptor fragment, and
\ registers the class drivers with the core.  Endpoint numbers are chosen by
\ the class files themselves.
\
\ Requires usb_core.fs and the class files it names below.

begin-module usb-device

  usb-core import
  usb-constants import
  usb-class-cdc import
  usb-class-msc import
  usb-class-ncm import

  \ ------------------------------------------------------------------
  \ Interface numbering
  \ ------------------------------------------------------------------

  \ The console keeps interfaces 0 and 1; anything added goes after it.
  0 constant cdc-first-interface
  cdc-first-interface cdc-interface-count + constant msc-first-interface
  msc-first-interface msc-interface-count + constant ncm-first-interface
  ncm-first-interface ncm-interface-count + constant usb-interface-count

  \ ------------------------------------------------------------------
  \ String descriptors
  \ ------------------------------------------------------------------

  : usb-string-1 ( -- addr ) c" zeptoforth" ;
  : usb-string-2 ( -- addr ) c" zeptoforth CDC Console" ;

  \ String descriptor indices 1 upwards; index 0 is the language ID, which
  \ the core supplies.  usb-string-3 is the serial number the core
  \ generates from the board's unique ID, and ncm-mac-string is the MAC
  \ address the NCM Ethernet functional descriptor points at.
  create usb-string-table
  ' usb-string-1 ,
  ' usb-string-2 ,
  ' usb-string-3 ,

  \ The next entry's index, which the NCM descriptors need
  here usb-string-table - cell / 1+ constant ncm-mac-string-index
  ' ncm-mac-string ,

  here usb-string-table - cell / constant usb-string-table-count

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

  \ The configuration descriptor header, followed by each class's own
  \ interface and endpoint descriptors in interface number order.
  create config-data
  \ Configuration Descriptor: wTotalLength is patched in below
  USB_DT_CONFIG :desc 2 allot usb-interface-count c, $01 c, $00 c,
    $80 c, $FA c, ;desc
  cdc-first-interface cdc-config-descriptors
  msc-first-interface msc-config-descriptors
  ncm-first-interface ncm-mac-string-index ncm-config-descriptors

  here config-data - cell align, constant config-data-size
  config-data-size config-data 2 + hcurrent!

  \ ------------------------------------------------------------------
  \ Bring-up
  \ ------------------------------------------------------------------

  \ Register this device's class drivers and descriptors, then start USB
  : init-usb ( -- )
    init-usb-class-registry
    cdc-first-interface register-cdc-class
    msc-first-interface register-msc-class
    ncm-first-interface register-ncm-class
    device-data config-data config-data-size
    usb-string-table usb-string-table-count usb-descriptors!
    init-usb-core
  ;

end-module
