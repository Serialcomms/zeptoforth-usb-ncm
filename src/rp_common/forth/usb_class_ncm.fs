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

\ USB CDC-NCM class driver, phase Z2: enumeration and link bring-up.
\
\ Owns two interfaces. The communication interface carries an interrupt IN
\ endpoint for notifications. The data interface has alternate setting 0,
\ with no endpoints, and alternate setting 1, which carries the bulk IN/OUT
\ pair; a host selects setting 1 to bring the link up, which is why the core
\ had to learn SET_INTERFACE before this file could exist.
\
\ At this phase the device enumerates, the host binds its NCM driver and
\ brings the data interface up, and received NTBs are counted and
\ discarded. Nothing is transmitted and no datagram is decoded; that is
\ phase Z3, which adds NTB-16 handling and the zeptoIP frame interface.
\ ncm-status reports what the host has done so far.
\
\ Requires usb_core.fs.

begin-module usb-class-ncm

  usb-core import
  usb-constants import

  task import

  \ ------------------------------------------------------------------
  \ Endpoint and interface allocation
  \ ------------------------------------------------------------------

  \ NCM data endpoint number (bulk, IN and OUT)
  2 constant ncm-data-ep

  \ NCM notification endpoint number (interrupt, IN only)
  5 constant ncm-notify-ep

  \ Endpoint addresses as they appear in the descriptors
  ncm-data-ep $80 or   constant ncm-data-ep-in
  ncm-data-ep          constant ncm-data-ep-out
  ncm-notify-ep $80 or constant ncm-notify-ep-in

  \ Maximum packet sizes.  A notification is at most a 8 byte header plus
  \ an 8 byte payload, so 16 bytes is the whole of the largest one.
  64 constant ncm-data-packet-size
  16 constant ncm-notify-packet-size

  \ Notification endpoint polling interval in milliseconds
  16 constant ncm-notify-interval

  \ Number of interfaces this class uses
  2 constant ncm-interface-count

  \ Alternate settings of the data interface
  0 constant ncm-data-alt-idle
  1 constant ncm-data-alt-active

  \ ------------------------------------------------------------------
  \ Sizes
  \ ------------------------------------------------------------------

  \ Smallest NTB size the specification permits either side to use
  2048 constant ncm-ntb-min-size

  \ Largest NTB we will send to the host, and the largest we accept from
  \ it.  Light use is assumed here, so one datagram per NTB is enough;
  \ raising these costs RAM in the assembly buffers.
  2048 constant ncm-ntb-in-max-size
  2048 constant ncm-ntb-out-max-size

  \ How many datagrams the host may pack into one NTB sent to us.  One
  \ keeps the receive path simple; it is a limit the host must respect.
  1 constant ncm-out-max-datagrams

  \ Largest Ethernet frame carried, which is zeptoIP's MTU plus a 14 byte
  \ Ethernet header
  1514 constant ncm-max-segment-size

  \ Link speed reported to the host, in bits per second.  Full speed USB
  \ cannot reach this; it is what the host displays.
  12000000 constant ncm-bitrate

  \ NTB parameter structure length in bytes
  28 constant ncm-ntb-parameters-size

  \ ------------------------------------------------------------------
  \ Class requests and notifications
  \ ------------------------------------------------------------------

  $43 constant NCM_SET_ETHERNET_PACKET_FILTER
  $80 constant NCM_GET_NTB_PARAMETERS
  $85 constant NCM_GET_NTB_INPUT_SIZE
  $86 constant NCM_SET_NTB_INPUT_SIZE

  $00 constant NCM_NOTIFY_NETWORK_CONNECTION
  $2A constant NCM_NOTIFY_CONNECTION_SPEED_CHANGE

  \ ------------------------------------------------------------------
  \ Class state
  \ ------------------------------------------------------------------

  \ This class's communication interface number, set at registration.  The
  \ data interface is the one after it.
  variable ncm-comm-interface

  \ The frame filter the host has asked us to apply
  variable ncm-packet-filter

  \ The NTB input size the host has selected
  variable ncm-ntb-input-size

  \ NTB parameter structure, answered to GET_NTB_PARAMETERS
  ncm-ntb-parameters-size aligned-buffer: ncm-ntb-parameters

  \ Notification buffer: an 8 byte header and up to 8 bytes of payload
  16 aligned-buffer: ncm-notification

  \ Which notification the interrupt endpoint is carrying
  0 constant ncm-notify-idle
  1 constant ncm-notify-speed
  2 constant ncm-notify-connection

  variable ncm-notify-state

  \ The MAC address as six octets, and as the counted string of 12
  \ uppercase hex characters the Ethernet functional descriptor points to
  6 buffer: ncm-mac-addr
  13 buffer: ncm-mac-string

  \ NTB assembly buffer for frames arriving from the host
  ncm-ntb-out-max-size buffer: ncm-rx-ntb

  \ How much of the NTB being received has been assembled so far
  variable ncm-rx-offset

  \ Counters, for bring-up diagnosis
  variable ncm-rx-ntbs
  variable ncm-rx-bytes
  variable ncm-rx-overruns

  \ Task carrying the NTB work, which must not run in the interrupt
  \ handler because decoding and handing frames onward can block
  variable ncm-mailbox
  variable ncm-task
  variable ncm-rx-event

  \ NCM data endpoint to Host
  usb-endpoint-profile buffer: EP2-to-Host
  \ NCM data endpoint to Pico
  usb-endpoint-profile buffer: EP2-to-Pico
  \ NCM notification endpoint to Host
  usb-endpoint-profile buffer: EP5-to-Host

  \ This class's data interface number
  : ncm-data-interface ( -- interface )
    ncm-comm-interface @ 1+
  ;

  \ Is the data interface carrying endpoints?
  : ncm-link-up? ( -- up? )
    ncm-data-interface usb-interface-alt@ ncm-data-alt-active =
  ;

  \ ------------------------------------------------------------------
  \ MAC address
  \ ------------------------------------------------------------------

  \ Render one nibble as an uppercase hex character
  : nibble>hex ( nibble -- c )
    dup 10 < if $30 + else 10 - $41 + then \ '0' to '9' then 'A' to 'F'
  ;

  \ Render the MAC octets into the counted string the host reads
  : render-ncm-mac-string ( -- )
    12 ncm-mac-string c!
    6 0 do
      ncm-mac-addr i + c@
      dup 4 rshift nibble>hex ncm-mac-string 1 + i 2 * + c!
      $0F and     nibble>hex ncm-mac-string 2 + i 2 * + c!
    loop
  ;

  \ Derive a locally administered unicast MAC address from the board's
  \ unique ID: the low bit of the first octet clear so it is not a
  \ multicast address, the next bit set so it is locally administered.
  : generate-ncm-mac ( -- )
    unique-id { id-low id-high }
    id-low $FF and $FE and $02 or ncm-mac-addr 0 + c!
    id-low  8 rshift $FF and      ncm-mac-addr 1 + c!
    id-low 16 rshift $FF and      ncm-mac-addr 2 + c!
    id-low 24 rshift $FF and      ncm-mac-addr 3 + c!
    id-high $FF and               ncm-mac-addr 4 + c!
    id-high 8 rshift $FF and      ncm-mac-addr 5 + c!
    render-ncm-mac-string
  ;

  \ ------------------------------------------------------------------
  \ Endpoint initialisation
  \ ------------------------------------------------------------------

  \ The notification endpoint goes live with the configuration, because the
  \ communication interface has no alternate settings
  : init-ncm-notify-endpoint ( -- )
    ncm-notify-packet-size true USB_EP_TYPE_INTERRUPT
      ncm-notify-ep EP5-to-Host init-usb-endpoint-x
  ;

  \ The data endpoints go live only with alternate setting 1
  : init-ncm-data-endpoints ( -- )
    ncm-data-packet-size true  USB_EP_TYPE_BULK
      ncm-data-ep EP2-to-Host init-usb-endpoint-x
    ncm-data-packet-size false USB_EP_TYPE_BULK
      ncm-data-ep EP2-to-Pico init-usb-endpoint-x
  ;

  \ Arm the data endpoint for the next packet from the host
  : ncm-arm-rx ( -- )
    EP2-to-Pico ncm-data-packet-size usb-receive-data-packet
  ;

  \ ------------------------------------------------------------------
  \ Notifications
  \ ------------------------------------------------------------------

  \ Lay down a notification header in the notification buffer
  : ncm-notification! { notification value length -- }
    $A1 ncm-notification 0 + c!
    notification ncm-notification 1 + c!
    value ncm-notification 2 + uh!
    ncm-comm-interface @ ncm-notification 4 + uh!
    length ncm-notification 6 + uh!
  ;

  \ Send the notification already laid down in the buffer
  : ncm-send-notification { bytes -- }
    true EP5-to-Host endpoint-busy? !
    EP5-to-Host bytes ncm-notification usb-start-transfer-to-host
  ;

  \ Tell the host the link speed, which it wants before it will carry
  \ traffic.  The payload is the downlink then the uplink bit rate.
  : ncm-send-connection-speed ( -- )
    NCM_NOTIFY_CONNECTION_SPEED_CHANGE 0 8 ncm-notification!
    ncm-bitrate ncm-notification  8 + !
    ncm-bitrate ncm-notification 12 + !
    16 ncm-send-notification
  ;

  \ Tell the host whether the link is up
  : ncm-send-network-connection { connected? -- }
    NCM_NOTIFY_NETWORK_CONNECTION
    connected? if 1 else 0 then
    0 ncm-notification!
    8 ncm-send-notification
  ;

  \ Report the link as up: speed first, then connection, which is the
  \ order hosts expect.  The second is sent when the first completes,
  \ because the endpoint carries one notification at a time.
  : ncm-report-link-up ( -- )
    ncm-notify-speed ncm-notify-state !
    ncm-send-connection-speed
  ;

  \ Notification endpoint buffer completion
  : ep5-handler-to-host ( -- )
    EP5-to-Host usb-toggle-data-pid
    false EP5-to-Host endpoint-busy? !
    ncm-notify-state @ ncm-notify-speed = if
      ncm-notify-connection ncm-notify-state !
      true ncm-send-network-connection
    else
      ncm-notify-idle ncm-notify-state !
    then
  ;

  \ ------------------------------------------------------------------
  \ Class requests
  \ ------------------------------------------------------------------

  \ Build the NTB parameter structure the host reads once at bring-up.
  \ The divisors, remainders and alignments describe where we need the
  \ host to place an NDP within an NTB.
  : init-ncm-ntb-parameters ( -- )
    ncm-ntb-parameters ncm-ntb-parameters-size 0 fill
    ncm-ntb-parameters-size ncm-ntb-parameters  0 + uh! \ wLength
    1                       ncm-ntb-parameters  2 + uh! \ NTB-16 only
    ncm-ntb-in-max-size     ncm-ntb-parameters  4 + !   \ dwNtbInMaxSize
    4                       ncm-ntb-parameters  8 + uh! \ wNdpInDivisor
    0                       ncm-ntb-parameters 10 + uh! \ wNdpInPayloadRemainder
    4                       ncm-ntb-parameters 12 + uh! \ wNdpInAlignment
    \ offset 14 is reserved and stays zero
    ncm-ntb-out-max-size    ncm-ntb-parameters 16 + !   \ dwNtbOutMaxSize
    4                       ncm-ntb-parameters 20 + uh! \ wNdpOutDivisor
    0                       ncm-ntb-parameters 22 + uh! \ wNdpOutPayloadRemainder
    4                       ncm-ntb-parameters 24 + uh! \ wNdpOutAlignment
    ncm-out-max-datagrams   ncm-ntb-parameters 26 + uh! \ wNtbOutMaxDatagrams
  ;

  \ Answer GET_NTB_PARAMETERS
  : ncm-get-ntb-parameters ( -- )
    ncm-ntb-parameters-size ncm-ntb-parameters
    usb-start-control-transfer-to-host
  ;

  \ Answer GET_NTB_INPUT_SIZE
  : ncm-get-ntb-input-size ( -- )
    4 ncm-ntb-input-size usb-start-control-transfer-to-host
  ;

  \ Receive the NTB input size the host has chosen, as the EP0 to-Pico
  \ callback, clamped to what we can actually produce
  : ncm-receive-ntb-input-size ( -- )
    EP0-to-Pico dpram-address @ @
    ncm-ntb-min-size max ncm-ntb-in-max-size min ncm-ntb-input-size !
    0 EP0-to-Pico callback-handler !
    usb-ack-control-out-request
  ;

  \ Arrange to receive the four byte data stage of SET_NTB_INPUT_SIZE
  : ncm-set-ntb-input-size ( -- )
    ['] ncm-receive-ntb-input-size EP0-to-Pico callback-handler !
    EP0-to-Pico 4 usb-receive-data-packet
  ;

  \ The host tells us which kinds of frame it wants to receive
  : ncm-set-packet-filter ( -- )
    usb-ack-control-out-request
    usb-setup setup-value h@ ncm-packet-filter !
  ;

  \ Handle an NCM class request directed to the host
  : ncm-request-to-host ( -- handled? )
    true { handled? }
    usb-setup setup-request c@ case
      NCM_GET_NTB_PARAMETERS of ncm-get-ntb-parameters endof
      NCM_GET_NTB_INPUT_SIZE of ncm-get-ntb-input-size endof
      false to handled?
    endcase
    handled?
  ;

  \ Handle an NCM class request directed to the Pico
  : ncm-request-to-pico ( -- handled? )
    true { handled? }
    usb-setup setup-request c@ case
      NCM_SET_ETHERNET_PACKET_FILTER of ncm-set-packet-filter endof
      NCM_SET_NTB_INPUT_SIZE of ncm-set-ntb-input-size endof
      false to handled?
    endcase
    handled?
  ;

  \ ------------------------------------------------------------------
  \ Receive path
  \ ------------------------------------------------------------------

  \ Append a received packet to the NTB being assembled, reporting
  \ whether it fitted
  : ncm-append-rx-packet { bytes -- fitted? }
    ncm-rx-offset @ bytes + ncm-ntb-out-max-size <= if
      EP2-to-Pico dpram-address @
      ncm-rx-ntb ncm-rx-offset @ + bytes move
      bytes ncm-rx-offset +!
      true
    else
      false
    then
  ;

  \ The host ends an NTB with a short packet, or with a zero length
  \ packet where the NTB is a whole number of packets long
  : ncm-rx-ntb-complete? ( bytes -- complete? )
    ncm-data-packet-size <
  ;

  \ Drop the NTB being assembled and start listening again
  : ncm-discard-rx-ntb ( -- )
    0 ncm-rx-offset !
    ncm-arm-rx
  ;

  \ Data endpoint buffer completion, from the host.  Assembling the NTB
  \ here is bounded work; what to do with a complete one is not, so that
  \ goes to the task.  The endpoint stays unarmed until the task has
  \ finished with the buffer.
  : ep2-handler-to-pico ( -- )
    EP2-to-Pico usb-update-transfer-bytes
    EP2-to-Pico usb-toggle-data-pid
    EP2-to-Pico transfer-bytes @ { bytes }
    bytes ncm-append-rx-packet if
      bytes ncm-rx-ntb-complete? if
        1 ncm-rx-event !
        0 ncm-task @ notify
      else
        ncm-arm-rx
      then
    else
      \ the host sent an NTB larger than we told it we would accept
      1 ncm-rx-overruns +!
      ncm-discard-rx-ntb
    then
  ;

  \ Data endpoint buffer completion, to the host.  Phase Z3 continues a
  \ multi-packet NTB from here.
  : ep2-handler-to-host ( -- )
    EP2-to-Host usb-update-transfer-bytes
    EP2-to-Host usb-toggle-data-pid
    false EP2-to-Host endpoint-busy? !
  ;

  \ Deal with one complete NTB. Phase Z3 decodes it here and passes its
  \ datagrams to zeptoIP; for now it is counted and dropped.
  : ncm-handle-rx-ntb ( -- )
    1 ncm-rx-ntbs +!
    ncm-rx-offset @ ncm-rx-bytes +!
    ncm-discard-rx-ntb
  ;

  \ ------------------------------------------------------------------
  \ Task
  \ ------------------------------------------------------------------

  : ncm-handler
    begin
      0 wait-notify-indefinite drop
      begin
        ncm-rx-event @ if
          0 ncm-rx-event !
          ncm-handle-rx-ntb
        then
      ncm-rx-event @ 0= until
    again
  ;

  : ncm-task-init ( -- )
    0 ncm-mailbox !
    0 ncm-rx-event !
    0 ['] ncm-handler 1024 256 512 spawn ncm-task !
    c" ncm-handler" ncm-task @ task-name!
    ncm-mailbox 1 ncm-task @ config-notify
    ncm-task @ run
  ;

  \ ------------------------------------------------------------------
  \ Alternate settings
  \ ------------------------------------------------------------------

  \ Bring the data interface up: endpoints live, listening, host told
  : ncm-start-data ( -- )
    init-ncm-data-endpoints
    0 ncm-rx-offset !
    ncm-arm-rx
    ncm-report-link-up
  ;

  \ Take the data interface down
  : ncm-stop-data ( -- )
    EP2-to-Host disable-usb-endpoint
    EP2-to-Pico disable-usb-endpoint
    0 ncm-rx-offset !
  ;

  \ The host selects alternate setting 1 on the data interface to bring
  \ the link up and 0 to take it down.  The communication interface has
  \ setting 0 alone.
  : ncm-set-interface { alt-setting interface -- accepted? }
    false { accepted? }
    interface ncm-data-interface = if
      alt-setting case
        ncm-data-alt-idle   of ncm-stop-data  true to accepted? endof
        ncm-data-alt-active of ncm-start-data true to accepted? endof
      endcase
    else
      alt-setting 0= to accepted?
    then
    accepted?
  ;

  \ ------------------------------------------------------------------
  \ Descriptors
  \ ------------------------------------------------------------------

  \ Emit the NCM interface and endpoint descriptors into the
  \ configuration descriptor being built.  first-interface is the
  \ communication interface and the data interface follows it;
  \ mac-string-index is the string descriptor holding the MAC address.
  : ncm-config-descriptors { first-interface mac-string-index -- }
    first-interface 1+ { data-interface }
    \ Interface Association Descriptor (IAD)
    11 :desc first-interface c, ncm-interface-count c,
      $02 c, $0D c, $00 c, $00 c, ;desc
    \ NCM Communication Class Interface Descriptor
    4 :desc first-interface c, $00 c, $01 c, $02 c, $0D c, $00 c,
      $00 c, ;desc
    \ CDC Functional Descriptor - Header (CDC Class revision 1.20)
    $24 :desc $00 c, $20 c, $01 c, ;desc
    \ CDC Functional Descriptor - Union
    $24 :desc $06 c, first-interface c, data-interface c, ;desc
    \ CDC Functional Descriptor - Ethernet Networking
    $24 :desc $0F c,
      mac-string-index c,                       \ iMACAddress
      $00 c, $00 c, $00 c, $00 c,               \ bmEthernetStatistics
      ncm-max-segment-size $FF and c,           \ wMaxSegmentSize, low
      ncm-max-segment-size 8 rshift $FF and c,  \ wMaxSegmentSize, high
      $00 c, $00 c,                             \ wNumberMCFilters
      $00 c,                                    \ bNumberPowerFilters
      ;desc
    \ CDC Functional Descriptor - NCM (version 1.00, no optional
    \ capabilities beyond the mandatory requests)
    $24 :desc $1A c, $00 c, $01 c, $00 c, ;desc
    \ Endpoint Descriptor: notification In
    5 :desc ncm-notify-ep-in c, $03 c, ncm-notify-packet-size c, $00 c,
      ncm-notify-interval c, ;desc
    \ NCM Data Class Interface Descriptor, alternate setting 0: idle,
    \ carrying no endpoints
    4 :desc data-interface c, ncm-data-alt-idle c, $00 c, $0A c, $00 c,
      $01 c, $00 c, ;desc
    \ NCM Data Class Interface Descriptor, alternate setting 1: active
    4 :desc data-interface c, ncm-data-alt-active c, $02 c, $0A c, $00 c,
      $01 c, $00 c, ;desc
    \ Endpoint Descriptor: data Out - Bulk Transfer Type
    5 :desc ncm-data-ep-out c, $02 c, ncm-data-packet-size c, $00 c,
      $00 c, ;desc
    \ Endpoint Descriptor: data In - Bulk Transfer Type
    5 :desc ncm-data-ep-in c, $02 c, ncm-data-packet-size c, $00 c,
      $00 c, ;desc
  ;

  \ ------------------------------------------------------------------
  \ Diagnostics
  \ ------------------------------------------------------------------

  \ Report what the host has done with this interface so far
  : ncm-status ( -- )
    ." MAC address:      " ncm-mac-string count type cr
    ." comm interface:   " ncm-comm-interface @ . cr
    ." data interface:   " ncm-data-interface . cr
    ." data alt setting: " ncm-data-interface usb-interface-alt@ . cr
    ." link up:          " ncm-link-up? if ." yes" else ." no" then cr
    ." packet filter:    " ncm-packet-filter @ . cr
    ." NTB input size:   " ncm-ntb-input-size @ . cr
    ." NTBs received:    " ncm-rx-ntbs @ . cr
    ." bytes received:   " ncm-rx-bytes @ . cr
    ." NTB overruns:     " ncm-rx-overruns @ . cr
  ;

  \ ------------------------------------------------------------------
  \ Class driver hooks and registration
  \ ------------------------------------------------------------------

  \ Called once at USB initialisation
  : init-ncm ( -- )
    generate-ncm-mac
    init-ncm-ntb-parameters
    ncm-ntb-in-max-size ncm-ntb-input-size !
    0 ncm-packet-filter !
    ncm-notify-idle ncm-notify-state !
    0 ncm-rx-offset !
    0 ncm-rx-ntbs !
    0 ncm-rx-bytes !
    0 ncm-rx-overruns !
    ncm-task-init
  ;

  \ Called when the host sets the device configuration.  Only the
  \ notification endpoint goes live; the data interface starts idle in
  \ alternate setting 0 and waits for the host to select setting 1.  The
  \ data endpoints are disabled explicitly, because the core returns the
  \ interface to setting 0 here and the hardware has to agree with it.
  : configure-ncm ( -- )
    ncm-stop-data
    init-ncm-notify-endpoint
    ncm-notify-idle ncm-notify-state !
  ;

  \ Called on bus reset, where the host has dropped everything.  A bus
  \ reset does not clear the endpoint control registers, so the data
  \ endpoints are disabled here too.
  : reset-ncm ( -- )
    ncm-stop-data
    ncm-notify-idle ncm-notify-state !
  ;

  \ Register the NCM class driver with the USB core
  : register-ncm-class { first-interface -- }
    register-usb-class { driver }
    first-interface ncm-comm-interface !
    first-interface ncm-interface-count driver class-interfaces!
    ['] init-ncm             driver class-init-hook !
    ['] configure-ncm        driver class-configured-hook !
    ['] reset-ncm            driver class-reset-hook !
    ['] ncm-request-to-host  driver class-request-to-host-hook !
    ['] ncm-request-to-pico  driver class-request-to-pico-hook !
    ['] ncm-set-interface    driver class-set-interface-hook !
    ['] ep2-handler-to-host  ncm-data-ep   register-ep-to-host
    ['] ep2-handler-to-pico  ncm-data-ep   register-ep-to-pico
    ['] ep5-handler-to-host  ncm-notify-ep register-ep-to-host
  ;

end-module
