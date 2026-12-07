/**
 * Copyright (c) 2020 Raspberry Pi (Trading) Ltd.
 *
 * SPDX-License-Identifier: BSD-3-Clause
 */

#include <stdio.h>

// Derived from pico-examples/usb/device/dev_lowlevel, which is
// Copyright (c) 2020 Raspberry Pi (Trading) Ltd, BSD-3-Clause.  The
// licence above is that file's and is unchanged.
//
// What this adds: both data endpoints use both of their hardware buffers,
// transfers run to any length rather than one packet, and the interrupt
// path is counted so that three things can be read off a UART rather than
// inferred from the datasheet.
//
//   1  can one buffer status interrupt stand for two completions?
//      BUFF_STATUS carries one bit per endpoint and direction, not one per
//      buffer, and the handler clears the bits it read before dispatching.
//      If "drained" exceeds "bits seen", the answer is yes, and a driver
//      that counts one completion per interrupt loses the rest.
//
//   2  what does BUFF_CPU_SHOULD_HANDLE report, and when does it change?
//      It is read only, so hardware maintains it, but whether it advances
//      when software empties a buffer or only when hardware fills one is
//      not stated in terms worth relying on.  Compared here against an
//      order tracked in software.
//
//   3  does buffer n carry DATA(n & 1) for as long as the buffers are
//      taken strictly in turn, across packets and across transfers?
//      If it does not, the host discards packets and the loopback fails
//      its own comparison.
//
// Pico
#include "pico/stdlib.h"

// For memcpy
#include <string.h>

// Include descriptor struct definitions
#include "usb_common.h"
// USB register definitions from pico-sdk
#include "hardware/regs/usb.h"
// USB hardware struct definitions from pico-sdk
#include "hardware/structs/usb.h"
// For interrupt enable and numbers
#include "hardware/irq.h"
// For resetting the USB controller
#include "hardware/resets.h"

// For masking interrupts around the resume below
#include "hardware/sync.h"

// Device descriptors
#include "dev_dbuf.h"

#define usb_hw_set ((usb_hw_t *)hw_set_alias_untyped(usb_hw))
#define usb_hw_clear ((usb_hw_t *)hw_clear_alias_untyped(usb_hw))

// Function prototypes for our device specific endpoint handlers defined
// later on
void ep0_in_handler(uint8_t *buf, uint16_t len);
void ep0_out_handler(uint8_t *buf, uint16_t len);
void ep1_out_handler(uint8_t *buf, uint16_t len);
void ep2_in_handler(uint8_t *buf, uint16_t len);

// Global device address
static bool should_set_address = false;
static uint8_t dev_addr = 0;
static volatile bool configured = false;

// Global data buffer for EP0
static uint8_t ep0_buf[64];

// Struct defining the device configuration
static struct usb_device_configuration dev_config = {
        .device_descriptor = &device_descriptor,
        .interface_descriptor = &interface_descriptor,
        .config_descriptor = &config_descriptor,
        .lang_descriptor = lang_descriptor,
        .descriptor_strings = descriptor_strings,
        .endpoints = {
                {
                        .descriptor = &ep0_out,
                        .handler = &ep0_out_handler,
                        .endpoint_control = NULL, // NA for EP0
                        .buffer_control = &usb_dpram->ep_buf_ctrl[0].out,
                        // EP0 in and out share a data buffer
                        .data_buffer = &usb_dpram->ep0_buf_a[0],
                },
                {
                        .descriptor = &ep0_in,
                        .handler = &ep0_in_handler,
                        .endpoint_control = NULL, // NA for EP0,
                        .buffer_control = &usb_dpram->ep_buf_ctrl[0].in,
                        // EP0 in and out share a data buffer
                        .data_buffer = &usb_dpram->ep0_buf_a[0],
                },
                {
                        .descriptor = &ep1_out,
                        .handler = &ep1_out_handler,
                        // EP1 starts at offset 0 for endpoint control
                        .endpoint_control = &usb_dpram->ep_ctrl[0].out,
                        .buffer_control = &usb_dpram->ep_buf_ctrl[1].out,
                        // First free EPX buffer, and the one after it: a
                        // double buffered endpoint needs both
                        .data_buffer = &usb_dpram->epx_data[0 * 64],
                        .double_buffered = true,
                        .held_buffer = -1,
                },
                {
                        .descriptor = &ep2_in,
                        .handler = &ep2_in_handler,
                        .endpoint_control = &usb_dpram->ep_ctrl[1].in,
                        .buffer_control = &usb_dpram->ep_buf_ctrl[2].in,
                        // Third free EPX buffer: the first two belong to
                        // EP1 OUT above
                        .data_buffer = &usb_dpram->epx_data[2 * 64],
                        .double_buffered = true,
                        .held_buffer = -1,
                }
        }
};

/**
 * @brief Given an endpoint address, return the usb_endpoint_configuration of that endpoint. Returns NULL
 * if an endpoint of that address is not found.
 *
 * @param addr
 * @return struct usb_endpoint_configuration*
 */
struct usb_endpoint_configuration *usb_get_endpoint_configuration(uint8_t addr) {
    struct usb_endpoint_configuration *endpoints = dev_config.endpoints;
    for (int i = 0; i < USB_NUM_ENDPOINTS; i++) {
        if (endpoints[i].descriptor && (endpoints[i].descriptor->bEndpointAddress == addr)) {
            return &endpoints[i];
        }
    }
    return NULL;
}

/**
 * @brief Given a C string, fill the EP0 data buf with a USB string descriptor for that string.
 *
 * @param C string you would like to send to the USB host
 * @return the length of the string descriptor in EP0 buf
 */
uint8_t usb_prepare_string_descriptor(const unsigned char *str) {
    // 2 for bLength + bDescriptorType + strlen * 2 because string is unicode. i.e. other byte will be 0
    uint8_t bLength = 2 + (strlen((const char *)str) * 2);
    static const uint8_t bDescriptorType = 0x03;

    volatile uint8_t *buf = &ep0_buf[0];
    *buf++ = bLength;
    *buf++ = bDescriptorType;

    uint8_t c;

    do {
        c = *str++;
        *buf++ = c;
        *buf++ = 0;
    } while (c != '\0');

    return bLength;
}

/**
 * @brief Take a buffer pointer located in the USB RAM and return as an offset of the RAM.
 *
 * @param buf
 * @return uint32_t
 */
static inline uint32_t usb_buffer_offset(volatile uint8_t *buf) {
    return (uint32_t) buf ^ (uint32_t) usb_dpram;
}

/**
 * @brief Set up the endpoint control register for an endpoint (if applicable. Not valid for EP0).
 *
 * @param ep
 */
void usb_setup_endpoint(const struct usb_endpoint_configuration *ep) {
    printf("Set up endpoint 0x%x with buffer address 0x%p\n", ep->descriptor->bEndpointAddress, ep->data_buffer);

    // EP0 doesn't have one so return if that is the case
    if (!ep->endpoint_control) {
        return;
    }

    // Get the data buffer as an offset of the USB controller's DPRAM
    uint32_t dpram_offset = usb_buffer_offset(ep->data_buffer);
    uint32_t reg = EP_CTRL_ENABLE_BITS
                   | EP_CTRL_INTERRUPT_PER_BUFFER
                   | (ep->double_buffered ? EP_CTRL_DOUBLE_BUFFERED_BITS : 0u)
                   | (ep->descriptor->bmAttributes << EP_CTRL_BUFFER_TYPE_LSB)
                   | dpram_offset;
    *ep->endpoint_control = reg;
    // INTERRUPT_PER_BUFFER, not INTERRUPT_PER_DOUBLE_BUFFER: the latter
    // raises nothing until two buffers have gone, and a block of an odd
    // number of packets would sit in a buffer with no interrupt behind it
    // until the next block arrived.  Worth trying as a separate run.
}

/**
 * @brief Set up the endpoint control register for each endpoint.
 *
 */
void usb_setup_endpoints() {
    const struct usb_endpoint_configuration *endpoints = dev_config.endpoints;
    for (int i = 0; i < USB_NUM_ENDPOINTS; i++) {
        if (endpoints[i].descriptor && endpoints[i].handler) {
            usb_setup_endpoint(&endpoints[i]);
        }
    }
}

/**
 * @brief Set up the USB controller in device mode, clearing any previous state.
 *
 */
void usb_device_init() {
    // Reset usb controller
    reset_unreset_block_num_wait_blocking(RESET_USBCTRL);

    // Clear any previous state in dpram just in case
    memset(usb_dpram, 0, sizeof(*usb_dpram)); // <1>

    // Enable USB interrupt at processor
    irq_set_enabled(USBCTRL_IRQ, true);

    // Mux the controller to the onboard usb phy
    usb_hw->muxing = USB_USB_MUXING_TO_PHY_BITS | USB_USB_MUXING_SOFTCON_BITS;

    // Force VBUS detect so the device thinks it is plugged into a host
    usb_hw->pwr = USB_USB_PWR_VBUS_DETECT_BITS | USB_USB_PWR_VBUS_DETECT_OVERRIDE_EN_BITS;

    // Enable the USB controller in device mode.
    usb_hw->main_ctrl = USB_MAIN_CTRL_CONTROLLER_EN_BITS;

    // Enable an interrupt per EP0 transaction
    usb_hw->sie_ctrl = USB_SIE_CTRL_EP0_INT_1BUF_BITS; // <2>

    // Enable interrupts for when a buffer is done, when the bus is reset,
    // and when a setup packet is received
    usb_hw->inte = USB_INTS_BUFF_STATUS_BITS |
                   USB_INTS_BUS_RESET_BITS |
                   USB_INTS_SETUP_REQ_BITS;

    // Set up endpoints (endpoint control registers)
    // described by device configuration
    usb_setup_endpoints();

    // Present full speed device by enabling pull up on DP
    usb_hw_set->sie_ctrl = USB_SIE_CTRL_PULLUP_EN_BITS;
}

/**
 * @brief Given an endpoint configuration, returns true if the endpoint
 * is transmitting data to the host (i.e. is an IN endpoint)
 *
 * @param ep, the endpoint configuration
 * @return true
 * @return false
 */
static inline bool ep_is_tx(struct usb_endpoint_configuration *ep) {
    return ep->descriptor->bEndpointAddress & USB_DIR_IN;
}

/**
 * @brief Starts a transfer on a given endpoint.
 *
 * @param ep, the endpoint configuration.
 * @param buf, the data buffer to send. Only applicable if the endpoint is TX
 * @param len, the length of the data in buf (this example limits max len to one packet - 64 bytes)
 */
void usb_start_transfer(struct usb_endpoint_configuration *ep, uint8_t *buf, uint16_t len) {
    // We are asserting that the length is <= 64 bytes for simplicity of the example.
    // For multi packet transfers see the tinyusb port.
    assert(len <= 64);

    printf("Start transfer of len %d on ep addr 0x%x\n", len, ep->descriptor->bEndpointAddress);

    // Prepare buffer control register value
    uint32_t val = len | USB_BUF_CTRL_AVAIL;

    if (ep_is_tx(ep)) {
        // Need to copy the data from the user buffer to the usb memory
        memcpy((void *) ep->data_buffer, (void *) buf, len);
        // Mark as full
        val |= USB_BUF_CTRL_FULL;
    }

    // Set pid and flip for next transfer
    val |= ep->next_pid ? USB_BUF_CTRL_DATA1_PID : USB_BUF_CTRL_DATA0_PID;
    ep->next_pid ^= 1u;

    *ep->buffer_control = val;
}

/**
 * @brief Send device descriptor to host
 *
 */
void usb_handle_device_descriptor(volatile struct usb_setup_packet *pkt) {
    const struct usb_device_descriptor *d = dev_config.device_descriptor;
    // EP0 in
    struct usb_endpoint_configuration *ep = usb_get_endpoint_configuration(EP0_IN_ADDR);
    // Always respond with pid 1
    ep->next_pid = 1;
    usb_start_transfer(ep, (uint8_t *) d, MIN(sizeof(struct usb_device_descriptor), pkt->wLength));
}

/**
 * @brief Send the configuration descriptor (and potentially the configuration and endpoint descriptors) to the host.
 *
 * @param pkt, the setup packet received from the host.
 */
void usb_handle_config_descriptor(volatile struct usb_setup_packet *pkt) {
    uint8_t *buf = &ep0_buf[0];

    // First request will want just the config descriptor
    const struct usb_configuration_descriptor *d = dev_config.config_descriptor;
    memcpy((void *) buf, d, sizeof(struct usb_configuration_descriptor));
    buf += sizeof(struct usb_configuration_descriptor);

    // If we more than just the config descriptor copy it all
    if (pkt->wLength >= d->wTotalLength) {
        memcpy((void *) buf, dev_config.interface_descriptor, sizeof(struct usb_interface_descriptor));
        buf += sizeof(struct usb_interface_descriptor);
        const struct usb_endpoint_configuration *ep = dev_config.endpoints;

        // Copy all the endpoint descriptors starting from EP1
        for (uint i = 2; i < USB_NUM_ENDPOINTS; i++) {
            if (ep[i].descriptor) {
                memcpy((void *) buf, ep[i].descriptor, sizeof(struct usb_endpoint_descriptor));
                buf += sizeof(struct usb_endpoint_descriptor);
            }
        }

    }

    // Send data
    // Get len by working out end of buffer subtract start of buffer
    uint32_t len = (uint32_t) buf - (uint32_t) &ep0_buf[0];
    usb_start_transfer(usb_get_endpoint_configuration(EP0_IN_ADDR), &ep0_buf[0], MIN(len, pkt->wLength));
}

/**
 * @brief Handle a BUS RESET from the host by setting the device address back to 0.
 *
 */
void usb_bus_reset(void) {
    // Set address back to 0
    dev_addr = 0;
    should_set_address = false;
    usb_hw->dev_addr_ctrl = 0;
    configured = false;
}

/**
 * @brief Send the requested string descriptor to the host.
 *
 * @param pkt, the setup packet from the host.
 */
void usb_handle_string_descriptor(volatile struct usb_setup_packet *pkt) {
    uint8_t i = pkt->wValue & 0xff;
    uint8_t len = 0;

    if (i == 0) {
        len = 4;
        memcpy(&ep0_buf[0], dev_config.lang_descriptor, len);
    } else {
        // Prepare fills in ep0_buf
        len = usb_prepare_string_descriptor(dev_config.descriptor_strings[i - 1]);
    }

    usb_start_transfer(usb_get_endpoint_configuration(EP0_IN_ADDR), &ep0_buf[0], MIN(len, pkt->wLength));
}

/**
 * @brief Sends a zero length status packet back to the host.
 */
void usb_acknowledge_out_request(void) {
    usb_start_transfer(usb_get_endpoint_configuration(EP0_IN_ADDR), NULL, 0);
}

/**
 * @brief Handles a SET_ADDR request from the host. The actual setting of the device address in
 * hardware is done in ep0_in_handler. This is because we have to acknowledge the request first
 * as a device with address zero.
 *
 * @param pkt, the setup packet from the host.
 */
void usb_set_device_address(volatile struct usb_setup_packet *pkt) {
    // Set address is a bit of a strange case because we have to send a 0 length status packet first with
    // address 0
    dev_addr = (pkt->wValue & 0xff);
    printf("Set address %d\r\n", dev_addr);
    // Will set address in the callback phase
    should_set_address = true;
    usb_acknowledge_out_request();
}

/**
 * @brief Handles a SET_CONFIGRUATION request from the host. Assumes one configuration so simply
 * sends a zero length status packet back to the host.
 *
 * @param pkt, the setup packet from the host.
 */
void usb_set_device_configuration(__unused volatile struct usb_setup_packet *pkt) {
    // Only one configuration so just acknowledge the request
    printf("Device Enumerated\r\n");
    usb_acknowledge_out_request();
    configured = true;
}

/**
 * @brief Respond to a setup packet from the host.
 *
 */
void usb_handle_setup_packet(void) {
    volatile struct usb_setup_packet *pkt = (volatile struct usb_setup_packet *) &usb_dpram->setup_packet;
    uint8_t req_direction = pkt->bmRequestType;
    uint8_t req = pkt->bRequest;

    // Reset PID to 1 for EP0 IN
    usb_get_endpoint_configuration(EP0_IN_ADDR)->next_pid = 1u;

    if (req_direction == USB_DIR_OUT) {
        if (req == USB_REQUEST_SET_ADDRESS) {
            usb_set_device_address(pkt);
        } else if (req == USB_REQUEST_SET_CONFIGURATION) {
            usb_set_device_configuration(pkt);
        } else {
            usb_acknowledge_out_request();
            printf("Other OUT request (0x%x)\r\n", pkt->bRequest);
        }
    } else if (req_direction == USB_DIR_IN) {
        if (req == USB_REQUEST_GET_DESCRIPTOR) {
            uint16_t descriptor_type = pkt->wValue >> 8;

            switch (descriptor_type) {
                case USB_DT_DEVICE:
                    usb_handle_device_descriptor(pkt);
                    printf("GET DEVICE DESCRIPTOR\r\n");
                    break;

                case USB_DT_CONFIG:
                    usb_handle_config_descriptor(pkt);
                    printf("GET CONFIG DESCRIPTOR\r\n");
                    break;

                case USB_DT_STRING:
                    usb_handle_string_descriptor(pkt);
                    printf("GET STRING DESCRIPTOR\r\n");
                    break;

                default:
                    printf("Unhandled GET_DESCRIPTOR type 0x%x\r\n", descriptor_type);
            }
        } else {
            printf("Other IN request (0x%x)\r\n", pkt->bRequest);
        }
    }
}


// ---------------------------------------------------------------------
// Double buffered endpoints
// ---------------------------------------------------------------------

#define EP_BUF_SIZE 64u
#define MAX_BLOCK   512u

// The block being received, and echoed back from the same place
static uint8_t block[MAX_BLOCK];
static volatile uint32_t block_len;
static volatile bool block_ready;
static volatile bool in_done;
static volatile uint32_t tx_len;

// Raw packet rate, one direction at a time.  A block beginning PERF
// followed by R or W and a four byte little endian count switches modes:
// R makes the device swallow that many bytes without copying or echoing
// them, then answer DONE, which times the OUT direction alone; W makes it
// send that many bytes of repeating pattern, which times IN alone.  The
// loopback echo stays as it is for everything else, but measures the two
// directions contending, not either one.
static volatile uint32_t sink_remaining;
static volatile bool sink_done;

// How long to sit in the interrupt before looking at the status register.
// Zero asks whether both buffers complete before the handler runs on their
// own; nonzero makes sure they do, which is the same thing a slow handler
// or a busier core would do.
static volatile uint32_t stall_us;

static volatile uint32_t irq_count;
static volatile uint32_t overruns;
static volatile uint32_t bits_seen[USB_NUM_ENDPOINTS * 2];
static volatile uint32_t drained[USB_NUM_ENDPOINTS * 2];
static volatile uint32_t drain_hist[4];
static volatile uint32_t sh_agree, sh_differ;
static volatile uint8_t sh_hw[8], sh_sw[8];
static volatile uint32_t sh_samples;

// ---------------------------------------------------------------------
// Copying to and from DPRAM.
//
// 0x50100000 sits in the ARMv8-M default Device memory region, where an
// unaligned access always faults, including ones that are legal on SRAM.
// The C library's memcpy is entitled to make them and does: its three
// byte tail is one byte then one halfword, and the halfword lands on an
// odd DPRAM address.  RP2040 never showed this because the M0+ faults on
// every unaligned access, so its library never makes any; the M33 build
// is allowed to on normal memory and cannot tell this is not normal
// memory.
//
// Byte at a time is not needed.  Only the DPRAM side has the rule, so
// these keep every DPRAM access aligned and move words once they can;
// the SRAM side takes unaligned words without complaint.
// ---------------------------------------------------------------------

static void copy_from_dpram(uint8_t *dst, const volatile uint8_t *src, uint n) {
    while (n && ((uintptr_t) src & 3u)) {
        *dst++ = *src++;
        n--;
    }
    while (n >= 4) {
        uint32_t word = *(const volatile uint32_t *) src;
        memcpy(dst, &word, 4);      // one str; SRAM takes it at any offset
        src += 4;
        dst += 4;
        n -= 4;
    }
    while (n) {
        *dst++ = *src++;
        n--;
    }
}

static void copy_to_dpram(volatile uint8_t *dst, const uint8_t *src, uint n) {
    while (n && ((uintptr_t) dst & 3u)) {
        *dst++ = *src++;
        n--;
    }
    while (n >= 4) {
        uint32_t word;
        memcpy(&word, src, 4);      // one ldr; SRAM gives it at any offset
        *(volatile uint32_t *) dst = word;
        src += 4;
        dst += 4;
        n -= 4;
    }
    while (n) {
        *dst++ = *src++;
        n--;
    }
}

// Buffer 0 is the low half of the buffer control register and buffer 1 the
// high half.  The halves are written one at a time: a 32 bit write to arm
// one would rewrite the other, which the hardware may be using.
static inline volatile uint16_t *buf_half(const struct usb_endpoint_configuration *ep, uint b) {
    return ((volatile uint16_t *) ep->buffer_control) + (b & 1u);
}

static inline volatile uint8_t *buf_data(const struct usb_endpoint_configuration *ep, uint b) {
    return ep->data_buffer + (b & 1u) * EP_BUF_SIZE;
}

// Buffer n carries DATA(n & 1).  The hardware takes the buffers in turn and
// a bulk PID toggles per packet, so the two agree for as long as every
// packet goes to the next buffer in sequence.
static inline uint16_t buf_pid(uint b) {
    return (b & 1u) ? USB_BUF_CTRL_DATA1_PID : USB_BUF_CTRL_DATA0_PID;
}

// The hardware clears AVAILABLE when it has finished with a buffer: filled
// it, on an endpoint out from the host, or sent it, on one in.
static inline bool buf_done(const struct usb_endpoint_configuration *ep, uint b) {
    return (*buf_half(ep, b) & USB_BUF_CTRL_AVAIL) == 0;
}

// AVAILABLE goes down in a second write.  dev_lowlevel sets it with the
// length in one write, which is fine for a single 64 byte transfer with
// nothing contending; the datasheet has it crossing into the USB clock
// domain, and zeptoforth and TinyUSB both separate it.  Build with
// -DDBUF_ONE_WRITE=1 to try it the other way.
#ifndef DBUF_ONE_WRITE
#define DBUF_ONE_WRITE 0
#endif

static inline void arm(const struct usb_endpoint_configuration *ep, uint b, uint16_t val) {
#if DBUF_ONE_WRITE
    *buf_half(ep, b) = val | USB_BUF_CTRL_AVAIL;
#else
    *buf_half(ep, b) = val;
    __compiler_memory_barrier();
    *buf_half(ep, b) = (uint16_t) (val | USB_BUF_CTRL_AVAIL);
#endif
}

static void arm_out(const struct usb_endpoint_configuration *ep, uint b) {
    arm(ep, b, (uint16_t) (buf_pid(b) | EP_BUF_SIZE));
}

static void arm_in(const struct usb_endpoint_configuration *ep, uint b,
                   const uint8_t *src, uint16_t len) {
    if (len) {
        copy_to_dpram(buf_data(ep, b), src, len);
    }
    arm(ep, b, (uint16_t) (buf_pid(b) | USB_BUF_CTRL_FULL | len));
}

// Does the hardware agree with the order tracked here?
static void check_should_handle(uint status_bit, uint expected) {
    uint hw = (usb_hw->buf_cpu_should_handle >> status_bit) & 1u;
    if (hw == expected) {
        sh_agree++;
    } else {
        sh_differ++;
    }
    if (sh_samples < 8) {
        sh_hw[sh_samples] = (uint8_t) hw;
        sh_sw[sh_samples] = (uint8_t) expected;
        sh_samples++;
    }
}

// Take every buffer the hardware has filled.  Nothing is taken while one
// is held: the buffer still armed at the end of a block would take the
// first packet of the next, and a held buffer reads as done, the same as a
// filled one.
static uint drain_out(struct usb_endpoint_configuration *ep) {
    uint taken = 0;
    while (ep->held_buffer < 0 && buf_done(ep, ep->next_buffer)) {
        uint b = ep->next_buffer;
        uint16_t len = (uint16_t) (*buf_half(ep, b) & USB_BUF_CTRL_LEN_MASK);
        if (sink_remaining) {
            // counting, not keeping: this is the packet rate alone
            sink_remaining = (len >= sink_remaining) ? 0
                                                     : sink_remaining - len;
            arm_out(ep, b);
            ep->next_buffer ^= 1u;
            taken++;
            if (sink_remaining == 0) {
                sink_done = true;
            }
            continue;
        }
        if (block_len + len <= MAX_BLOCK) {
            if (len) {
                copy_from_dpram(block + block_len, buf_data(ep, b), len);
            }
            block_len += len;
        } else {
            overruns++;
        }
        taken++;
        if (len < EP_BUF_SIZE) {
            // A short packet ends the block.  This buffer is not handed
            // back: the hardware takes them in turn, so leaving it here
            // stops the endpoint at exactly this point and the host is
            // answered with NAKs until the block has been dealt with.
            ep->held_buffer = (int) b;
            ep->next_buffer ^= 1u;
            block_ready = true;
            break;
        }
        arm_out(ep, b);
        ep->next_buffer ^= 1u;
    }
    return taken;
}

// Interrupts are masked across this because the handler drains the same
// buffers and tests held_buffer: between arming the held buffer and
// clearing the mark, an interrupt would see one still held and take
// nothing, leaving the packet until whatever arrives next.
// ... and take anything that arrived while the block was being dealt
// with, which the interrupt handler will not do on its own: a packet
// landing in the buffer that was still armed raised its interrupt while
// the hold was in force, the handler correctly took nothing, and that
// interrupt is now spent.  The Forth original drains here for exactly
// this reason; the first version of this port did not, and wedged at the
// first block whose next packet beat the resume.
static void resume_out(struct usb_endpoint_configuration *ep) {
    uint32_t save = save_and_disable_interrupts();
    block_len = 0;
    if (ep->held_buffer >= 0) {
        arm_out(ep, (uint) ep->held_buffer);
        ep->held_buffer = -1;
    }
    drain_out(ep);
    restore_interrupts(save);
}

static uint in_buffer(const struct usb_endpoint_configuration *ep, uint32_t index) {
    return (ep->packet_parity + index) & 1u;
}

// What packet n carries.  Nothing, for the last packet of a transfer whose
// length divides exactly: that is the zero length packet the host needs to
// see the end.
static uint16_t in_len(uint32_t index) {
    uint32_t sent = index * EP_BUF_SIZE;
    if (sent >= tx_len) {
        return 0;
    }
    uint32_t left = tx_len - sent;
    return (uint16_t) (left > EP_BUF_SIZE ? EP_BUF_SIZE : left);
}

static bool fill_in(struct usb_endpoint_configuration *ep) {
    uint32_t i = ep->packets_filled;
    if (i >= ep->packets_total) {
        return false;
    }
    // An echoed block fits the buffer, so the offset is just i * 64; a
    // sourced one repeats the buffer for as long as the count asks.
    arm_in(ep, in_buffer(ep, i),
           block + (i * EP_BUF_SIZE) % MAX_BLOCK, in_len(i));
    ep->packets_filled = i + 1;
    return true;
}

static void start_in(struct usb_endpoint_configuration *ep, uint32_t len) {
    tx_len = len;
    // the terminating zero length packet is counted in
    ep->packets_total = (len + EP_BUF_SIZE) / EP_BUF_SIZE;
    ep->packets_filled = 0;
    ep->packets_done = 0;
    fill_in(ep);
    fill_in(ep);
}

// However many packets have gone.  One interrupt can stand for both
// buffers, so everything finished is counted here and not one per call.
static uint drain_in(struct usb_endpoint_configuration *ep) {
    uint taken = 0;
    while (ep->packets_done < ep->packets_filled
           && buf_done(ep, in_buffer(ep, ep->packets_done))) {
        ep->packets_done++;
        fill_in(ep);
        taken++;
    }
    if (ep->packets_total && ep->packets_done >= ep->packets_total) {
        ep->packet_parity = (ep->packet_parity + ep->packets_total) & 1u;
        ep->packets_total = 0;
        in_done = true;
    }
    return taken;
}

static struct usb_endpoint_configuration *ep_for(uint ep_num, bool in) {
    uint8_t ep_addr = (uint8_t) (ep_num | (in ? USB_DIR_IN : 0));
    for (uint i = 0; i < USB_NUM_ENDPOINTS; i++) {
        struct usb_endpoint_configuration *ep = &dev_config.endpoints[i];
        if (ep->descriptor && ep->handler
            && ep->descriptor->bEndpointAddress == ep_addr) {
            return ep;
        }
    }
    return NULL;
}

/**
 * @brief Notify an endpoint that a transfer has completed.
 *
 * @param ep, the endpoint to notify.
 */
static void usb_handle_ep_buff_done(struct usb_endpoint_configuration *ep) {
    uint32_t buffer_control = *ep->buffer_control;
    // Get the transfer length for this endpoint
    uint16_t len = buffer_control & USB_BUF_CTRL_LEN_MASK;

    // Call that endpoints buffer done handler
    ep->handler((uint8_t *) ep->data_buffer, len);
}

/**
 * @brief Find the endpoint configuration for a specified endpoint number and
 * direction and notify it that a transfer has completed.
 *
 * @param ep_num
 * @param in
 */
static void usb_handle_buff_done(uint ep_num, bool in) {
    uint8_t ep_addr = ep_num | (in ? USB_DIR_IN : 0);
    printf("EP %d (in = %d) done\n", ep_num, in);
    for (uint i = 0; i < USB_NUM_ENDPOINTS; i++) {
        struct usb_endpoint_configuration *ep = &dev_config.endpoints[i];
        if (ep->descriptor && ep->handler) {
            if (ep->descriptor->bEndpointAddress == ep_addr) {
                usb_handle_ep_buff_done(ep);
                return;
            }
        }
    }
}

/**
 * @brief Handle a "buffer status" irq. This means that one or more
 * buffers have been sent / received. Notify each endpoint where this
 * is the case.
 */
static void usb_handle_buff_status() {
    irq_count++;
    if (stall_us) {
        busy_wait_us_32(stall_us);
    }

    uint32_t remaining_buffers = usb_hw->buf_status;

    uint bit = 1u;
    for (uint i = 0; remaining_buffers && i < USB_NUM_ENDPOINTS * 2; i++) {
        if (remaining_buffers & bit) {
            // clear this in advance
            usb_hw_clear->buf_status = bit;
            // IN transfer for even i, OUT transfer for odd i
            bool in = !(i & 1u);
            struct usb_endpoint_configuration *ep = ep_for(i >> 1u, in);
            if (ep && ep->double_buffered) {
                uint taken;
                if (in) {
                    check_should_handle(i, in_buffer(ep, ep->packets_done));
                    taken = drain_in(ep);
                } else {
                    check_should_handle(i, ep->next_buffer);
                    taken = drain_out(ep);
                }
                bits_seen[i]++;
                drained[i] += taken;
                drain_hist[taken < 3 ? taken : 3]++;
            } else {
                usb_handle_buff_done(i >> 1u, in);
            }
            remaining_buffers &= ~bit;
        }
        bit <<= 1u;
    }
}

/**
 * @brief USB interrupt handler
 *
 */
#ifdef __cplusplus
extern "C" {
#endif
/// \tag::isr_setup_packet[]
void isr_usbctrl(void) {
    // USB interrupt handler
    uint32_t status = usb_hw->ints;
    uint32_t handled = 0;

    // Setup packet received
    if (status & USB_INTS_SETUP_REQ_BITS) {
        handled |= USB_INTS_SETUP_REQ_BITS;
        usb_hw_clear->sie_status = USB_SIE_STATUS_SETUP_REC_BITS;
        usb_handle_setup_packet();
    }
/// \end::isr_setup_packet[]

    // Buffer status, one or more buffers have completed
    if (status & USB_INTS_BUFF_STATUS_BITS) {
        handled |= USB_INTS_BUFF_STATUS_BITS;
        usb_handle_buff_status();
    }

    // Bus is reset
    if (status & USB_INTS_BUS_RESET_BITS) {
        printf("BUS RESET\n");
        handled |= USB_INTS_BUS_RESET_BITS;
        usb_hw_clear->sie_status = USB_SIE_STATUS_BUS_RESET_BITS;
        usb_bus_reset();
    }

    if (status ^ handled) {
        panic("Unhandled IRQ 0x%x\n", (uint) (status ^ handled));
    }
}
#ifdef __cplusplus
}
#endif

/**
 * @brief EP0 in transfer complete. Either finish the SET_ADDRESS process, or receive a zero
 * length status packet from the host.
 *
 * @param buf the data that was sent
 * @param len the length that was sent
 */
void ep0_in_handler(__unused uint8_t *buf, __unused uint16_t len) {
    if (should_set_address) {
        // Set actual device address in hardware
        usb_hw->dev_addr_ctrl = dev_addr;
        should_set_address = false;
    } else {
        // Receive a zero length status packet from the host on EP0 OUT
        struct usb_endpoint_configuration *ep = usb_get_endpoint_configuration(EP0_OUT_ADDR);
        usb_start_transfer(ep, NULL, 0);
    }
}

void ep0_out_handler(__unused uint8_t *buf, __unused uint16_t len) {
}

// Device specific functions
// Both data endpoints are drained in usb_handle_buff_status, which is
// where the counting is, so these are not reached.  They stay because the
// endpoint table wants a handler per endpoint and ep_for only matches an
// endpoint that has one.  No printf: printing from the interrupt is slow
// enough to change what is being measured, and would guarantee the very
// condition the stall is there to control.
void ep1_out_handler(__unused uint8_t *buf, __unused uint16_t len) {
}

void ep2_in_handler(__unused uint8_t *buf, __unused uint16_t len) {
}

static void report(uint32_t blocks, uint32_t len) {
    printf("\nblock %lu: %lu bytes echoed, stall %lu us\n",
           (unsigned long) blocks, (unsigned long) len,
           (unsigned long) stall_us);
    printf("  interrupts %lu   overruns %lu\n",
           (unsigned long) irq_count, (unsigned long) overruns);
    for (uint i = 0; i < USB_NUM_ENDPOINTS * 2; i++) {
        if (bits_seen[i]) {
            printf("  ep%u %-3s  bits %lu  buffers drained %lu%s\n",
                   i >> 1u, (i & 1u) ? "out" : "in",
                   (unsigned long) bits_seen[i],
                   (unsigned long) drained[i],
                   drained[i] > bits_seen[i]
                     ? "   <-- one interrupt stood for more than one buffer"
                     : "");
        }
    }
    printf("  drained per bit: 0:%lu 1:%lu 2:%lu 3+:%lu\n",
           (unsigned long) drain_hist[0], (unsigned long) drain_hist[1],
           (unsigned long) drain_hist[2], (unsigned long) drain_hist[3]);
    printf("  buf_cpu_should_handle: agreed %lu, differed %lu\n",
           (unsigned long) sh_agree, (unsigned long) sh_differ);
    if (sh_samples) {
        printf("  first readings (hardware/software):");
        for (uint i = 0; i < sh_samples; i++) {
            printf(" %u/%u", sh_hw[i], sh_sw[i]);
        }
        printf("\n");
    }
}

// ---------------------------------------------------------------------
// When it dies, say where.  The default handler is a silent loop, which
// on this board looks like the UART stopping mid word.  This one prints
// the stacked registers and the fault status straight through the UART
// registers: stdio cannot be used here, because the fault may have
// happened while main held stdio's lock, and taking it again would turn
// a report into a deadlock.
// ---------------------------------------------------------------------

static void fault_putc(char c) {
    uart_putc_raw(uart_default, c);
}

static void fault_puts(const char *t) {
    while (*t) {
        if (*t == '\n') {
            fault_putc('\r');
        }
        fault_putc(*t++);
    }
}

static void fault_hex(uint32_t v) {
    for (int shift = 28; shift >= 0; shift -= 4) {
        fault_putc("0123456789abcdef"[(v >> shift) & 0xF]);
    }
}

static void fault_item(const char *name, uint32_t v) {
    fault_puts(name);
    fault_hex(v);
}

static void fault_report(uint32_t *frame) __attribute__((used));

// Naked, because a compiled prologue pushes registers before the stack
// pointer can be read, and every value reported is then two words below
// the real frame.  The first report from hardware was exactly that: an
// apparently impossible crash that was this handler misreading its own
// stack.  Nothing may touch the stack before MSP is captured.
void __attribute__((naked)) isr_hardfault(void) {
    __asm volatile (
        "mrs r0, msp\n"
        "b fault_report\n");
}

static void fault_report(uint32_t *frame) {
    fault_puts("\n\nHARD FAULT\n");
    fault_item("  pc   ", frame[6]);
    fault_item("  lr   ", frame[5]);
    fault_item("\n  r0   ", frame[0]);
    fault_item("  r1   ", frame[1]);
    fault_item("\n  r2   ", frame[2]);
    fault_item("  r3   ", frame[3]);
    fault_item("\n  xpsr ", frame[7]);
    fault_item("\n  sp   ", (uint32_t) frame);
    // configurable fault status, bus fault address, memmanage address
    fault_item("\n  cfsr ", *(volatile uint32_t *) 0xE000ED28u);
    fault_item("  bfar ", *(volatile uint32_t *) 0xE000ED38u);
    fault_item("  mmfar ", *(volatile uint32_t *) 0xE000ED34u);
    // hard fault status says whether this was an escalation, and the
    // secure fault registers say from what: this binary runs in the
    // secure state, so a wild jump often lands as a secure fault first
    fault_item("\n  hfsr ", *(volatile uint32_t *) 0xE000ED2Cu);
    fault_item("  sfsr ", *(volatile uint32_t *) 0xE000EDE4u);
    fault_item("  sfar ", *(volatile uint32_t *) 0xE000EDE8u);
    // the words above the frame, in case anything else was pushed
    fault_puts("\n  stack");
    for (uint i = 8; i < 16; i++) {
        fault_putc(' ');
        fault_hex(frame[i]);
    }
    fault_puts("\n");
    while (1) {
        tight_loop_contents();
    }
}

int main(void) {
    stdio_init_all();
    printf("USB double buffered loopback, derived from dev_lowlevel\n");
    usb_device_init();

    // Wait until configured
    while (!configured) {
        tight_loop_contents();
    }

    struct usb_endpoint_configuration *out =
        usb_get_endpoint_configuration(EP1_OUT_ADDR);
    struct usb_endpoint_configuration *in =
        usb_get_endpoint_configuration(EP2_IN_ADDR);

    // Both buffers, in order, so buffer 0 takes the first packet and
    // carries DATA0
    block_len = 0;
    out->next_buffer = 0;
    out->held_buffer = -1;
    arm_out(out, 0);
    arm_out(out, 1);
    printf("listening on EP1 OUT with both buffers\n");

    uint32_t blocks = 0;
    uint64_t last_progress = time_us_64();
    bool dumped = false;
    while (1) {
        // Nothing has moved for two seconds: say exactly where everything
        // stands, once, so a wedge reports itself instead of sitting
        // silent.  The raw register halves are the part that matters -
        // they show AVAILABLE, FULL, the PID and the length as the
        // hardware sees them, not as this program believes them to be.
        if (!dumped && time_us_64() - last_progress > 2000000) {
            dumped = true;
            printf("\nstuck after block %lu:\n", (unsigned long) blocks);
            printf("  irqs %lu  ep1 out bits %lu drained %lu  "
                   "ep2 in bits %lu drained %lu\n",
                   (unsigned long) irq_count,
                   (unsigned long) bits_seen[3], (unsigned long) drained[3],
                   (unsigned long) bits_seen[4], (unsigned long) drained[4]);
            printf("  out: next %u held %d block_len %lu ready %d  "
                   "halves %04x %04x\n",
                   out->next_buffer, out->held_buffer,
                   (unsigned long) block_len, block_ready,
                   *buf_half(out, 0), *buf_half(out, 1));
            printf("  in: filled %lu done %lu total %lu parity %lu  "
                   "halves %04x %04x\n",
                   (unsigned long) in->packets_filled,
                   (unsigned long) in->packets_done,
                   (unsigned long) in->packets_total,
                   (unsigned long) in->packet_parity,
                   *buf_half(in, 0), *buf_half(in, 1));
            printf("  buf_status %08lx  should_handle %08lx\n",
                   (unsigned long) usb_hw->buf_status,
                   (unsigned long) usb_hw->buf_cpu_should_handle);
        }
        if (sink_done) {
            sink_done = false;
            memcpy(block, "DONE", 4);
            start_in(in, 4);
            while (!in_done) {
                tight_loop_contents();
            }
            in_done = false;
            printf("sink finished: interrupts %lu\n",
                   (unsigned long) irq_count);
        }
        if (block_ready) {
            uint32_t len = block_len;
            block_ready = false;
            if (len == 9 && memcmp(block, "PERF", 4) == 0) {
                uint32_t count = (uint32_t) block[5]
                               | ((uint32_t) block[6] << 8)
                               | ((uint32_t) block[7] << 16)
                               | ((uint32_t) block[8] << 24);
                char mode = (char) block[4];
                // the stall is a correctness experiment; left on, a rate
                // measurement measures the stall, as the first run showed:
                // 8412 interrupts times 250 us was 2.1 of its 2.8 seconds
                stall_us = 0;
                for (uint32_t i = 0; i < MAX_BLOCK; i++) {
                    block[i] = (uint8_t) (i * 7 + 1);
                }
                if (mode == 'R') {
                    printf("sinking %lu bytes\n", (unsigned long) count);
                    sink_remaining = count;
                    resume_out(out);
                } else if (mode == 'W') {
                    printf("sourcing %lu bytes\n", (unsigned long) count);
                    start_in(in, count);
                    while (!in_done) {
                        tight_loop_contents();
                    }
                    in_done = false;
                    resume_out(out);
                } else {
                    resume_out(out);
                }
                continue;
            }
            start_in(in, len);
            while (!in_done) {
                tight_loop_contents();
            }
            in_done = false;
            resume_out(out);
            blocks++;
            last_progress = time_us_64();
            dumped = false;
            report(blocks, len);
            // Having answered whether both buffers complete before the
            // handler runs of their own accord, make sure they do.
            if (blocks == 16 && stall_us == 0) {
                stall_us = 250;
                printf("\n--- stalling the handler 250 us, so both buffers "
                       "finish before it looks ---\n");
            }
        }
        tight_loop_contents();
    }
}
