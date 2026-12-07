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
\ VERSION  V02  2026-12-07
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
\ The sequence here works from the top of the stack down, so that at each
\ step the other end has already been told what is coming:
\
\   1  tell the host the network link is down
\   2  wait for the host to take the data interface down itself
\   3  stop the data endpoints, if the host has not
\   4  remove the device, which is the detach
\   5  wait for the host to finish its removal
\   6  reset
\
\ Step 2 is what makes it orderly rather than merely soft.  Told the link
\ is down, the host's NCM driver deselects the data interface's alternate
\ setting, which runs the class's own stop path and stops traffic before
\ anything is pulled away.  Steps 3 and 4 are there for a host that does
\ not bother, and the waits are bounded so neither can hang the console.
\
\ Step 4 is usb-remove-device from usb_core.fs, which clears the interrupt
\ enables and flags before the serial interface control, where the pullup
\ lives, and the controller last.  Clearing the pullup on its own, as V01
\ did, leaves interrupts enabled across the detach.
\
\ Each wait is a value, so it can be changed from the console without
\ reloading: notify-ms, link-down-ms, detach-settle-ms.
\
\ On a build whose console is USB CDC this takes the console away, so the
\ detach and the reset have to be the same word and the later progress
\ lines will not be seen.  On a UART console build the console is
\ unaffected and usb-orderly-detach can be used on its own.

begin-module usb-reboot

  usb-core import
  usb-constants import
  usb-class-ncm import

  \ How long to wait for a notification to reach the host, before and
  \ after sending the one that says the link is down
  100 value notify-ms

  \ How long to give the host to take the data interface down once it has
  \ been told the link is down
  500 value link-down-ms

  \ How long to stay detached before resetting.  The host needs only
  \ milliseconds to process a disconnect, but a hub that is slow to notice
  \ is the reason this exists, so the wait is generous rather than minimal.
  250 value detach-settle-ms

  \ Which copy of this file is loaded
  : usb-reboot-version ( -- )
    ." usb_detach V02 2026-12-07" cr
  ;

  \ Wait for a condition to hold, up to a limit, polling once a
  \ millisecond.  True if it held before the limit ran out.
  : wait-until ( xt limit-ms -- met? )
    0 0 { xt limit waited met? }
    begin
      xt execute to met?
      met? not waited limit < and
    while
      1 ms
      1 +to waited
    repeat
    met?
  ;

  \ Is the notification endpoint free to carry another notification?
  \ ncm-send-notification does not check, so asking first is what keeps
  \ this from writing over one still in flight.
  : notify-idle? ( -- idle? )
    ncm-notify-state @ ncm-notify-idle =
    EP5-to-Host endpoint-busy? @ 0= and
  ;

  \ Has the host taken the data interface down?
  : link-down? ( -- down? )
    ncm-data-live? @ 0=
  ;

  \ Tell the host the link is down, if there is a link and the endpoint is
  \ free to say so.  A courtesy: the teardown goes ahead either way.
  : report-link-down ( -- )
    ncm-link-up? if
      ['] notify-idle? notify-ms wait-until if
        false ncm-send-network-connection
        ['] notify-idle? notify-ms wait-until drop
      then
    then
  ;

  \ Give the host the chance to take the link down itself
  : wait-host-link-down ( -- down? )
    ['] link-down? link-down-ms wait-until
  ;

  \ Clear the interrupt enables and flags, then the serial interface
  \ control where the pullup lives, then the controller
  : usb-detach ( -- )
    usb-remove-device
  ;

  \ The whole sequence short of the reset, so it can be watched on a UART
  \ console without the board going away
  : usb-orderly-detach ( -- )
    report-link-down
    ." link down reported" cr
    wait-host-link-down if
      ." host released the interface" cr
    else
      ." host did not release it in " link-down-ms . ." ms" cr
    then
    ncm-stop-data
    usb-detach
    ." detached" cr
    detach-settle-ms ms
  ;

  \ Orderly detach, then reset
  : usb-detach-reboot ( -- )
    usb-orderly-detach
    reboot
  ;

end-module
