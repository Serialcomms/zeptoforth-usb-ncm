\ Copyright (c) 2026 Serialcomms (GitHub)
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

\ FILE     extra/rp_common/usb_detach.fs
\ VERSION  V01  2026-12-06
\
\ grep VERSION for the copy on disk, usb-reboot::usb-reboot-version on the
\ console for the copy loaded.

\ Leave the USB bus tidily before a reset.
\
\ reboot resets the chip with the USB peripheral still attached: the pullup
\ goes away with the rest of it, so the host sees the device disappear
\ rather than detach, possibly mid-transaction.  A host that handles that
\ well re-enumerates on the next boot and nothing is noticed.  A hub with
\ marginal firmware can be left wedged, needing the cable pulled.
\
\ usb_core.fs attaches by setting the pullup:
\
\   USB_SIE_CTRL_PULLUP_EN USB_SIE_CONTROL bis!
\
\ Clearing it is a soft detach, which is what a device does when it is
\ unplugged, so the host runs its normal removal path. Waiting afterwards
\ gives the host time to finish that before the chip resets underneath it.
\
\ On a build whose console is USB CDC this takes the console away, so the
\ detach and the reset have to be the same word; there is no opportunity to
\ type anything in between.  On a UART console build the console is
\ unaffected and usb-detach can be used on its own.

begin-module usb-reboot

  usb-constants import

  \ How long to leave the bus detached before resetting.  The host needs
  \ only milliseconds to process a disconnect, but a hub that is slow to
  \ notice is the reason this exists, so the wait is generous rather than
  \ minimal.  A value, so it can be raised without reloading.
  250 value detach-settle-ms

  \ Which copy of this file is loaded
  : usb-reboot-version ( -- )
    ." usb_detach V01 2026-12-06" cr
  ;

  \ Drop the pullup, so the host sees a detach rather than a disappearance
  : usb-detach ( -- )
    USB_SIE_CTRL_PULLUP_EN USB_SIE_CONTROL bic!
  ;

  \ Detach, let the host deal with it, then reset
  : usb-detach-reboot ( -- )
    usb-detach
    detach-settle-ms ms
    reboot
  ;

end-module
