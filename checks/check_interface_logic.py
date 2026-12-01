#!/usr/bin/env python3
"""Model the Z1 interface logic from usb_core.fs and check it against what
USB requires, including the NCM case (a data interface with two alternate
settings) that Z1 exists to make possible.

This models the Forth control flow, so it catches design and bounds errors.
It does not compile the Forth.
"""

MAX_USB_INTERFACES = 8
RECIPIENT_INTERFACE = 1

ACK, STALL = "ACK", "STALL"


class TooManyInterfaces(Exception):
    pass


class ClassDriver:
    def __init__(self, name, set_interface_hook=None,
                 request_to_host=None, request_to_pico=None):
        self.name = name
        self.first_interface = 0
        self.interface_count = 0
        self.set_interface_hook = set_interface_hook
        self.request_to_host = request_to_host
        self.request_to_pico = request_to_pico

    # : class-interfaces!
    def set_interfaces(self, first, count):
        if not first + count <= MAX_USB_INTERFACES:
            raise TooManyInterfaces(self.name)
        self.first_interface = first
        self.interface_count = count

    # : class-owns-interface?
    def owns(self, interface):
        return (interface >= self.first_interface
                and interface < self.first_interface + self.interface_count)


class Core:
    def __init__(self):
        self.drivers = []
        self.alts = [0] * MAX_USB_INTERFACES

    # : init-usb-interface-alts
    def reset_alts(self):
        self.alts = [0] * MAX_USB_INTERFACES

    # : usb-class-for-interface
    def class_for_interface(self, interface):
        found = 0
        for driver in self.drivers:
            if not found and driver.owns(interface):
                found = driver
        return found

    # : usb-select-interface-alt
    def select_alt(self, alt_setting, interface):
        accepted = False
        driver = self.class_for_interface(interface)
        if driver:
            hook = driver.set_interface_hook
            if hook:
                accepted = hook(alt_setting, interface)
            else:
                accepted = alt_setting == 0
        return accepted

    # : usb-set-interface
    def set_interface(self, interface, alt_setting):
        if self.select_alt(alt_setting, interface):
            self.alts[interface] = alt_setting
            return ACK
        return STALL

    # : usb-get-interface
    def get_interface(self, interface):
        if self.class_for_interface(interface):
            return self.alts[interface]
        return STALL

    # : usb-addressed-class
    def addressed_class(self, recipient, w_index):
        if recipient == RECIPIENT_INTERFACE:
            return self.class_for_interface(w_index)
        return 0

    # : dispatch-class-request-to-host
    def dispatch_to_host(self, recipient, w_index, request):
        driver = self.addressed_class(recipient, w_index)
        taker = []
        if driver and driver.request_to_host and driver.request_to_host(request):
            return driver.name
        # fall back: offer to every class driver in turn
        for d in self.drivers:
            if not taker and d.request_to_host and d.request_to_host(request):
                taker.append(d.name)
        return taker[0] if taker else None


def build(*specs):
    """specs: (driver, first_interface, count)"""
    core = Core()
    for driver, first, count in specs:
        driver.set_interfaces(first, count)
        core.drivers.append(driver)
    return core


failures = []


def check(label, got, want):
    ok = got == want
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}: {got!r}"
          + ("" if ok else f"  (wanted {want!r})"))
    if not ok:
        failures.append(label)


# --- the device as it stands after Z1: CDC interfaces 0-1, MSC interface 2 ---
cdc = ClassDriver("cdc", request_to_host=lambda r: r == 0x21)
msc = ClassDriver("msc", request_to_host=lambda r: r == 0xFE)
core = build((cdc, 0, 2), (msc, 2, 1))

print("CDC + MSC, every interface having only alternate setting 0:")
check("SET_INTERFACE(iface 0, alt 0)", core.set_interface(0, 0), ACK)
check("SET_INTERFACE(iface 1, alt 0)", core.set_interface(1, 0), ACK)
check("SET_INTERFACE(iface 2, alt 0)", core.set_interface(2, 0), ACK)
check("SET_INTERFACE(iface 0, alt 1) rejected", core.set_interface(0, 1), STALL)
check("SET_INTERFACE(iface 3, unowned)", core.set_interface(3, 0), STALL)
check("GET_INTERFACE(iface 1)", core.get_interface(1), 0)
check("GET_INTERFACE(iface 2)", core.get_interface(2), 0)
check("GET_INTERFACE(iface 7, unowned)", core.get_interface(7), STALL)
print()

print("class request routing:")
check("CDC GET_LINE_CODING, wIndex 0",
      core.dispatch_to_host(RECIPIENT_INTERFACE, 0, 0x21), "cdc")
check("MSC GET_MAX_LUN, wIndex 2",
      core.dispatch_to_host(RECIPIENT_INTERFACE, 2, 0xFE), "msc")
check("CDC request with wrong wIndex still served (fallback)",
      core.dispatch_to_host(RECIPIENT_INTERFACE, 2, 0x21), "cdc")
check("request with no interface recipient still served (fallback)",
      core.dispatch_to_host(0, 0, 0x21), "cdc")
check("unknown request taken by nobody",
      core.dispatch_to_host(RECIPIENT_INTERFACE, 0, 0x99), None)
print()

# --- what Z2/Z3 will add: NCM comm interface + data interface with alt 0/1 ---
NCM_FIRST = 3
NCM_COMM = NCM_FIRST
NCM_DATA = NCM_FIRST + 1


def ncm_set_interface(alt_setting, interface):
    """The NCM data interface carries endpoints only in alternate setting 1;
    the communication interface has setting 0 alone."""
    if interface == NCM_DATA:
        return alt_setting in (0, 1)
    return alt_setting == 0


ncm = ClassDriver("ncm", set_interface_hook=ncm_set_interface,
                  request_to_host=lambda r: r in (0x80, 0x85))
core = build((cdc, 0, 2), (msc, 2, 1), (ncm, NCM_FIRST, 2))

print("with NCM added, data interface having alternate settings 0 and 1:")
check("SET_INTERFACE(ncm data, alt 1) brings the link up",
      core.set_interface(NCM_DATA, 1), ACK)
check("GET_INTERFACE(ncm data) now reports 1",
      core.get_interface(NCM_DATA), 1)
check("SET_INTERFACE(ncm data, alt 0) takes it down",
      core.set_interface(NCM_DATA, 0), ACK)
check("GET_INTERFACE(ncm data) back to 0", core.get_interface(NCM_DATA), 0)
check("SET_INTERFACE(ncm data, alt 2) rejected",
      core.set_interface(NCM_DATA, 2), STALL)
check("SET_INTERFACE(ncm comm, alt 1) rejected",
      core.set_interface(NCM_COMM, 1), STALL)
check("SET_INTERFACE(ncm comm, alt 0)", core.set_interface(NCM_COMM, 0), ACK)
check("CDC still routes correctly alongside NCM",
      core.dispatch_to_host(RECIPIENT_INTERFACE, 0, 0x21), "cdc")
check("NCM GET_NTB_PARAMETERS routes to NCM",
      core.dispatch_to_host(RECIPIENT_INTERFACE, NCM_COMM, 0x80), "ncm")
print()

print("alternate settings are reset by SET_CONFIGURATION and bus reset:")
core.set_interface(NCM_DATA, 1)
check("data interface selected", core.get_interface(NCM_DATA), 1)
core.reset_alts()
check("after reset", core.get_interface(NCM_DATA), 0)
print()

print("interface table bound:")
try:
    build((cdc, 0, 2), (msc, 2, 1), (ncm, 7, 2))
    check("registering past max-usb-interfaces raises", "no error", "raised")
except TooManyInterfaces:
    check("registering past max-usb-interfaces raises", "raised", "raised")
try:
    build((cdc, 0, 2), (msc, 2, 1), (ncm, 6, 2))
    check("registering up to max-usb-interfaces allowed", "allowed", "allowed")
except TooManyInterfaces:
    check("registering up to max-usb-interfaces allowed", "raised", "allowed")

print()
if failures:
    print(f"FAIL: {len(failures)} check(s) failed")
    raise SystemExit(1)
print("PASS: all interface logic checks")
