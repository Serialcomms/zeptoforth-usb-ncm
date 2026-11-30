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

\ zeptoIP frame interface for the USB CDC-NCM class driver, after the
\ pattern of the ENC28J60 driver.
\
\ The class driver itself is compiled into the image and knows nothing of
\ zeptoIP; this module joins the two. A received frame goes into the
\ receive queue, and zeptoIP's frame process takes it from there. A frame
\ zeptoIP wants sent goes into the transmit queue, and the class driver's
\ own task takes it from there.
\
\ There is no runner task here. The ENC28J60 needs one to sequence SPI and
\ DMA, but the class driver already has a task and it is the only thing
\ that may touch the data endpoint, so the transmit pump runs there: a put
\ into the transmit queue calls ncm-kick-tx, and the class driver runs the
\ pump on its own task. That keeps one owner for the endpoint.
\
\ Requires buffer_queue.fs and frame_interface.fs. Load before the net
\ stack, as the ENC28J60 driver is.

begin-module usb-ncm-frame

  oo import
  frame-interface import
  buffer-queue import
  usb-class-ncm import

  begin-module usb-ncm-frame-internal

    \ How many received frames the queue holds.  Light use is assumed, so
    \ these are shallower than the ENC28J60's; each frame costs its own
    \ slot in RAM.
    8 constant rx-frame-count

    \ How many frames waiting to be sent the queue holds
    4 constant tx-frame-count

    \ The largest frame the link carries, which the class driver decides
    ncm-max-segment-size constant usb-ncm-frame-size

    \ One queue slot: a frame plus the queue's own per-frame overhead
    usb-ncm-frame-size cell + constant frame-slot-size

    \ The IP MTU, which is the largest frame less its Ethernet header
    1500 constant usb-ncm-mtu

  end-module> import

  \ Frames dropped on arrival because the receive queue was full.  An
  \ Ethernet device drops rather than blocks, and blocking in the class
  \ driver's frame handler would stall reception for everything.
  variable usb-ncm-rx-drops

  \ The USB NCM frame interface
  <frame-interface> begin-class <usb-ncm-frame-interface>

    continue-module usb-ncm-frame-internal

      \ Receive buffer queue data
      frame-slot-size rx-frame-count * cell align member usb-ncm-rx-queue-data

      \ Transmit buffer queue data
      frame-slot-size tx-frame-count * cell align member usb-ncm-tx-queue-data

      \ Receive buffer queue
      <buffer-queue> class-size member usb-ncm-rx-queue

      \ Transmit buffer queue
      <buffer-queue> class-size member usb-ncm-tx-queue

    end-module

  end-class

  \ There is one of these, because the board has one USB port and so one
  \ NCM function.  The class driver's handlers are plain execution tokens
  \ with no argument for an object, so this is how they find it.
  variable the-usb-ncm-frame-interface

  \ Take a frame the host sent us.  This runs on the class driver's task.
  : usb-ncm-rx-frame { addr bytes -- }
    the-usb-ncm-frame-interface @ { self }
    self if
      addr bytes self poll-put-rx-frame 0= if
        1 usb-ncm-rx-drops +!
      then
    then
  ;

  \ Hand the class driver the next frame waiting to be sent, if it can
  \ take one.  One frame is in flight at a time, so this sends at most
  \ one; the driver calls back when that one is done.  This runs on the
  \ class driver's task.
  : usb-ncm-pump-tx ( -- )
    the-usb-ncm-frame-interface @ { self }
    self if
      ncm-tx-ready? if
        self poll-tx-frame if
          \ taken, or refused as too large: either way it leaves the
          \ queue, so one bad frame cannot block the ones behind it
          ncm-send-frame drop
          self retire-tx-frame
        else
          2drop
        then
      then
    then
  ;

  \ Implement the USB NCM frame interface
  <usb-ncm-frame-interface> begin-implement

    \ Constructor
    :noname { self -- }
      self <frame-interface>->new

      self usb-ncm-rx-queue-data
      frame-slot-size rx-frame-count * cell align
      <buffer-queue> self usb-ncm-rx-queue init-object

      self usb-ncm-tx-queue-data
      frame-slot-size tx-frame-count * cell align
      <buffer-queue> self usb-ncm-tx-queue init-object

      0 usb-ncm-rx-drops !

      \ take delivery of frames from the class driver
      self the-usb-ncm-frame-interface !
      ['] usb-ncm-rx-frame ncm-frame-handler!
      ['] usb-ncm-pump-tx  ncm-tx-handler!
    ; define new

    \ Get the MTU size
    :noname ( self -- bytes )
      drop usb-ncm-mtu
    ; define mtu-size@

    \ Get the MAC address, as the cell pair zeptoIP uses: the high cell
    \ holds the first two octets and the low cell the remaining four.
    :noname ( self -- D: mac-addr )
      drop
      ncm-mac-addr 2 + c@ 24 lshift
      ncm-mac-addr 3 + c@ 16 lshift or
      ncm-mac-addr 4 + c@  8 lshift or
      ncm-mac-addr 5 + c@           or
      ncm-mac-addr 0 + c@  8 lshift
      ncm-mac-addr 1 + c@           or
    ; define mac-addr@

    \ Set the MAC address.  The host was told this address in a descriptor
    \ when it enumerated the device and cannot be told another without the
    \ device being enumerated again, so this is ignored.
    :noname ( D: mac-addr self -- )
      2drop drop
    ; define mac-addr!

    \ Add a MAC address to the multicast filter.  There is no filter in
    \ the device: the host decides what it sends us.
    :noname ( D: mac-addr self -- )
      2drop drop
    ; define add-multicast-filter

    \ Remove a MAC address from the multicast filter
    :noname ( D: mac-addr self -- )
      2drop drop
    ; define remove-multicast-filter

    \ Attempt to put a received frame
    :noname ( addr bytes self -- success? )
      usb-ncm-rx-queue poll-put-buffer
    ; define poll-put-rx-frame

    \ Put a received frame
    :noname ( addr bytes self -- )
      usb-ncm-rx-queue put-buffer
    ; define put-rx-frame

    \ Get a received frame
    :noname ( self -- addr bytes )
      usb-ncm-rx-queue get-buffer
    ; define get-rx-frame

    \ Poll a received frame
    :noname ( self -- addr bytes found? )
      usb-ncm-rx-queue poll-buffer
    ; define poll-rx-frame

    \ Retire a received frame
    :noname ( self -- )
      usb-ncm-rx-queue retire-buffer
    ; define retire-rx-frame

    \ Attempt to put a frame to transmit
    :noname { addr bytes self -- success? }
      addr bytes self usb-ncm-tx-queue poll-put-buffer
      dup if ncm-kick-tx then
    ; define poll-put-tx-frame

    \ Put a frame to transmit
    :noname ( addr bytes self -- )
      { self }
      self usb-ncm-tx-queue put-buffer
      ncm-kick-tx
    ; define put-tx-frame

    \ Get a frame to transmit
    :noname ( self -- addr bytes )
      usb-ncm-tx-queue get-buffer
    ; define get-tx-frame

    \ Poll a frame to transmit
    :noname ( self -- addr bytes found? )
      usb-ncm-tx-queue poll-buffer
    ; define poll-tx-frame

    \ Retire a frame to transmit
    :noname ( self -- )
      usb-ncm-tx-queue retire-buffer
    ; define retire-tx-frame

  end-implement

  \ Report the queue side of the link, to go with ncm-status
  : usb-ncm-frame-status ( -- )
    ." receive queue drops: " usb-ncm-rx-drops @ . cr
    ." transmit ready:      " ncm-tx-ready? if ." yes" else ." no" then cr
    ." link up:             " ncm-link-up? if ." yes" else ." no" then cr
  ;

end-module
