add_executable(dev_dbuf
        dev_dbuf.c
        )

target_link_libraries(dev_dbuf PRIVATE pico_stdlib hardware_resets hardware_irq)

# Report flash and RAM use at link time
target_link_options(dev_dbuf PRIVATE "-Wl,--print-memory-usage")

pico_add_extra_outputs(dev_dbuf)

# Console on UART, not USB: this program owns the USB controller
pico_enable_stdio_usb(dev_dbuf 0)
pico_enable_stdio_uart(dev_dbuf 1)
