# Double buffered USB loopback

VERSION V02 2026-12-07

A bare metal RP2040/RP2350 USB device that echoes EP1 OUT to EP2 IN with
both hardware buffers in use on each endpoint, derived from
`pico-examples/usb/device/dev_lowlevel`.

It exists to answer, on silicon and over a UART, three questions that were
being settled by reading the datasheet and got settled wrongly twice.

## What it answers

**Can one buffer status interrupt stand for two completions?**
`USB_BUFFER_STATUS` carries one bit per endpoint and direction, not one per
buffer, and the handler clears the bits it read before dispatching
anything. If the report shows `buffers drained` above `bits` for an
endpoint, the answer is yes, and a driver that counts one completion per
interrupt loses the rest. That is what wedged the transmit side of the
Forth driver: `packets-done` never reached `packets-total`, the endpoint
stayed busy, and nothing was sent again.

The first sixteen blocks run with the handler as fast as it can be, which
asks whether both buffers finish before it looks of their own accord. After
that the handler stalls 250 us before reading the status register, which
makes sure they do. Both halves are reported, so the difference between
"can happen" and "does happen" is visible rather than argued about.

**What does `BUFF_CPU_SHOULD_HANDLE` report, and when does it change?**
It is `io_ro_32` in the SDK headers for both parts, so hardware maintains
it and software cannot nudge it. Whether it advances when software empties
a buffer or only when hardware fills one is not stated in terms worth
relying on. The report counts how often it agrees with an order tracked in
software and prints the first eight readings of each.

**Does buffer n carry DATA(n & 1) indefinitely?**
The hardware takes the buffers in turn and a bulk PID toggles per packet,
so the two should agree for as long as every packet goes to the next buffer
in sequence - including across transfers, where a block of an odd number of
packets leaves the next block starting on the other buffer. If that is
wrong the host discards packets and the host script's comparison fails.

## Building

Copy the directory into a `pico-examples` checkout:

    cp -r tools/dev_dbuf <pico-examples>/usb/device/dev_dbuf

Add it to `usb/device/CMakeLists.txt`:

    add_subdirectory(dev_dbuf)

Then build as any other example. The console is on UART, not USB, because
this program owns the USB controller:

    picotool load -x dev_dbuf.uf2

It is written against the RP2040 original and uses only
`hardware/structs/usb.h` and `hardware/structs/usb_dpram.h`, which exist
for both parts, but it has not been built for either here.

## Running

With the UART console open:

    python3 dev_dbuf_host.py

Lengths can be given as arguments to look at one case:

    python3 dev_dbuf_host.py 128 129

A length that is a whole number of packets is followed by an explicit zero
length write, because there is no short packet to mark the end and libusb
sends exactly what it is given.

## Packet rate

    python3 dev_dbuf_host.py --perf 1048576

times each direction on its own: `--sink` writes a megabyte the device
counts and discards, which is the OUT packet rate with nothing else on the
bus, and `--source` reads a megabyte it generates, the same for IN.  The
ordinary loopback run measures the two directions contending and is not a
packet rate.

What the numbers mean here: full speed bulk tops out near 1216 kB/s.  The
C NCM stack on the same board measures 6 to 7 Mbit/s with iperf, 62 to 72
percent of that.  The single buffered zeptoforth driver measured 0.21 ms a
packet, which is about 300 kB/s.  Where this program lands, single against
double buffered, says how much of the gap is bus discipline and how much
is everything above it.

## What is different from dev_lowlevel

- `EP_CTRL_DOUBLE_BUFFERED_BITS` on both data endpoints, and EP2 IN moved
  to the third free DPRAM buffer: a double buffered endpoint needs two.
- Transfers of any length up to 512 bytes. The original asserts 64 and says
  to see the TinyUSB port for more, so it never has two buffers in flight
  or a terminating zero length packet to get right.
- The buffer control register is written as two 16 bit halves. A 32 bit
  write would rewrite the half the hardware may be using.
- `AVAILABLE` goes down in a second write. The original sets it with the
  length in one, which is fine for a single 64 byte transfer with nothing
  contending; the datasheet has it crossing into the USB clock domain, and
  zeptoforth and TinyUSB both separate it. Build with `-DDBUF_ONE_WRITE=1`
  to try it the other way.
- `INTERRUPT_PER_BUFFER`, not `INTERRUPT_PER_DOUBLE_BUFFER`. The latter
  raises nothing until two buffers have gone, so a block of an odd number
  of packets would sit in a buffer with no interrupt behind it until the
  next block arrived. Worth a separate run to confirm that is what happens.
- The end of a received block holds one buffer back rather than aborting or
  clearing anything. The published faults in other drivers on this silicon
  are all in the abort path, around a short packet at the end of a
  transfer, so there is no abort path here.
- No `printf` in the interrupt. Printing there is slow enough to change
  what is being measured, and would guarantee the very condition the stall
  is there to control.
