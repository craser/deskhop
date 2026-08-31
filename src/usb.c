/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 * Copyright (c) 2025 Hrvoje Cavrak
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3.
 *
 * See the file LICENSE for the full license text.
 */

#include "main.h"
#include "control.h"

/* ================================================== *
 * ===========  TinyUSB Device Callbacks  =========== *
 * ================================================== */

/* Invoked when we get GET_REPORT control request.
 * We are expected to fill buffer with the report content, update reqlen
 * and return its length. We return 0 to STALL the request. */
uint16_t tud_hid_get_report_cb(uint8_t instance,
                               uint8_t report_id,
                               hid_report_type_t report_type,
                               uint8_t *buffer,
                               uint16_t request_len) {
    return 0;
}

/**
 * Computer controls our LEDs by sending USB SetReport messages with a payload
 * of just 1 byte and report type output. It's type 0x21 (USB_REQ_DIR_OUT |
 * USB_REQ_TYP_CLASS | USB_REQ_REC_IFACE) Request code for SetReport is 0x09,
 * report type is 0x02 (HID_REPORT_TYPE_OUTPUT). We get a set_report callback
 * from TinyUSB device HID and then figure out what to do with the LEDs.
 */
void tud_hid_set_report_cb(uint8_t instance,
                           uint8_t report_id,
                           hid_report_type_t report_type,
                           uint8_t const *buffer,
                           uint16_t bufsize) {

    /* We received a report on the config report ID */
    if (instance == ITF_NUM_HID_VENDOR && report_id == REPORT_ID_VENDOR) {
        /* Security - only if config mode is enabled are we allowed to do anything. While the report_id
           isn't even advertised when not in config mode, security must always be explicit and never assume */
        if (!global_state.config_mode_active)
            return;

        /* We insist on a fixed size packet. No overflows. */
        if (bufsize != RAW_PACKET_LENGTH)
            return;

        uart_packet_t *packet = (uart_packet_t *) (buffer + START_LENGTH);

        /* Only a certain packet types are accepted */
        if (!validate_packet(packet))
            return;

        process_packet(packet, &global_state);
    }

    /* Only other set report we care about is LED state change, and that's exactly 1 byte long */
    if (report_id != REPORT_ID_KEYBOARD || bufsize != 1 || report_type != HID_REPORT_TYPE_OUTPUT)
        return;

    uint8_t leds = buffer[0];

    /* If we are using caps lock LED to indicate the chosen output, that has priority */
    if (global_state.config.kbd_led_as_indicator) {
        leds = leds & 0xFD; /* 1111 1101 (Clear Caps Lock bit) */

        if (global_state.active_output)
            leds |= KEYBOARD_LED_CAPSLOCK;
    }

    global_state.keyboard_leds[BOARD_ROLE] = leds;

    /* If the board has a keyboard connected directly, restore those leds. */
    if (global_state.keyboard_connected && CURRENT_BOARD_IS_ACTIVE_OUTPUT)
        restore_leds(&global_state);

    /* Always send to the other one, so it is aware of the change */
    send_value(leds, KBD_SET_REPORT_MSG);
}

/* Invoked when device is mounted */
void tud_mount_cb(void) {
    global_state.tud_connected = true;
}

/* Invoked when device is unmounted */
void tud_umount_cb(void) {
    global_state.tud_connected = false;

#ifdef DH_DEBUG
    /* Without this, a partial command line typed by one CDC host session
       could be completed by whatever host connects next - see control_reset
       in control.c. */
    control_reset();
#endif
}

/* ================================================== *
 * ===============  USB HOST Section  =============== *
 * ================================================== */

void tuh_hid_umount_cb(uint8_t dev_addr, uint8_t instance) {
    uint8_t itf_protocol = tuh_hid_interface_protocol(dev_addr, instance);

    DEBUG_USB("Device unmounted addr=%d instance=%d proto=%s",
              dev_addr, instance,
              itf_protocol == HID_ITF_PROTOCOL_KEYBOARD ? "KEYBOARD" :
              itf_protocol == HID_ITF_PROTOCOL_MOUSE ? "MOUSE" : "OTHER");

    if (dev_addr > MAX_DEVICES || instance >= MAX_INTERFACES)
        return;

    hid_interface_t *iface = &global_state.iface[dev_addr-1][instance];

    switch (itf_protocol) {
        case HID_ITF_PROTOCOL_KEYBOARD:
            global_state.keyboard_connected = false;
            break;

        case HID_ITF_PROTOCOL_MOUSE:
            break;
    }

    /* Also clear the interface structure, otherwise plugging something else later
       might be a fun (and confusing) experience */
    memset(iface, 0, sizeof(hid_interface_t));
}

/* General USB device mount callback - catches ALL devices, not just HID */
void tuh_mount_cb(uint8_t dev_addr) {
    DEBUG_USB("GENERAL: Device mounted at address %d", dev_addr);
}

/* General USB device unmount callback */
void tuh_umount_cb(uint8_t dev_addr) {
    DEBUG_USB("GENERAL: Device unmounted from address %d", dev_addr);
}

void tuh_hid_mount_cb(uint8_t dev_addr, uint8_t instance, uint8_t const *desc_report, uint16_t desc_len) {
    uint8_t itf_protocol = tuh_hid_interface_protocol(dev_addr, instance);

    DEBUG_USB("Device mounted addr=%d instance=%d proto=%s desc_len=%d",
              dev_addr, instance,
              itf_protocol == HID_ITF_PROTOCOL_KEYBOARD ? "KEYBOARD" :
              itf_protocol == HID_ITF_PROTOCOL_MOUSE ? "MOUSE" : "OTHER",
              desc_len);

#ifdef DH_DEBUG
    if (dh_log_enabled(DH_LOG_DESC)) {
        DEBUG_DESC("addr=%d instance=%d desc_len=%d", dev_addr, instance, desc_len);
        /* 16 bytes per line keeps each log message well under the 256-byte
           format buffer and makes the dump easy to read and to reassemble. */
        for (uint16_t off = 0; off < desc_len; off += 16) {
            char     hex[16 * 3 + 1];
            int      n   = 0;
            uint16_t end = (off + 16 < desc_len) ? off + 16 : desc_len;

            for (uint16_t i = off; i < end; i++)
                n += sprintf(hex + n, "%02x ", desc_report[i]);

            DEBUG_DESC("%04x: %s", off, hex);
        }
        DEBUG_DESC("addr=%d end", dev_addr);
    }
#endif

    if (dev_addr > MAX_DEVICES || instance >= MAX_INTERFACES)
        return;

    /* Get interface information */
    hid_interface_t *iface = &global_state.iface[dev_addr-1][instance];

    /* Set unconditionally, before any protocol- or parser-specific logic, so
       it is true for every mounted interface including ones the parser
       recognises nothing in - see the field comment in hid_parser.h. */
    iface->mounted  = true;
    iface->protocol = tuh_hid_get_protocol(dev_addr, instance);

    /* Safeguard against memory corruption in case the number of instances exceeds our maximum */
    if (instance >= MAX_INTERFACES)
        return;

    /* Parse the report descriptor into our internal structure. */
    parse_report_descriptor(iface, desc_report, desc_len);

    switch (itf_protocol) {
        case HID_ITF_PROTOCOL_KEYBOARD:
            if (global_state.config.enforce_ports && BOARD_ROLE == OUTPUT_B)
                return;

            if (global_state.config.force_kbd_boot_protocol)
                tuh_hid_set_protocol(dev_addr, instance, HID_PROTOCOL_BOOT);

            /* Keeping this is required for setting leds from device set_report callback */
            global_state.kbd_dev_addr       = dev_addr;
            global_state.kbd_instance       = instance;
            global_state.keyboard_connected = true;
            break;

        case HID_ITF_PROTOCOL_MOUSE:
            if (global_state.config.enforce_ports && BOARD_ROLE == OUTPUT_A)
                return;

            /* Switch to using report protocol instead of boot, it's more complicated but
               at least we get all the information we need (looking at you, mouse wheel) */
            if (tuh_hid_get_protocol(dev_addr, instance) == HID_PROTOCOL_BOOT) {
                tuh_hid_set_protocol(dev_addr, instance, HID_PROTOCOL_REPORT);
            }
            break;

        case HID_ITF_PROTOCOL_NONE:
            break;
    }
    /* Flash local led to indicate a device was connected */
    blink_led(&global_state);

    /* Also signal the other board to flash LED, to enable easy verification if serial works */
    send_value(ENABLE, FLASH_LED_MSG);

    /* Kick off the report querying */
    tuh_hid_receive_report(dev_addr, instance);
}

#ifdef DH_DEBUG
static void debug_print_report(uint8_t dev_addr, uint8_t instance, const uint8_t *report, uint16_t len) {
    if (!dh_log_enabled(DH_LOG_HIDIN))
        return;

    /* Zero-length interrupt IN packets reach this path (TinyUSB invokes the
       callback unconditionally on transfer completion), and when len == 0
       the formatting loop below never runs. Without this initialiser, "%s"
       would read uninitialised stack until it happened to hit a NUL - which
       could run long enough to make vsnprintf clamp and drop the trailing
       newline, corrupting line framing. */
    char hex[32 * 3 + 1] = {0};
    int  n = 0;
    /* Reports longer than 32 bytes are rare; truncation is marked so a reader
       never mistakes a clipped dump for a short report. */
    uint16_t shown = (len > 32) ? 32 : len;

    for (uint16_t i = 0; i < shown; i++)
        n += sprintf(hex + n, "%02x ", report[i]);

    DEBUG_HID("in addr=%d inst=%d len=%d: %s%s",
              dev_addr, instance, len, hex, (len > shown) ? "(truncated)" : "");
}
#endif

/* Invoked when received report from device via interrupt endpoint */
void tuh_hid_report_received_cb(uint8_t dev_addr, uint8_t instance, uint8_t const *report, uint16_t len) {
    uint8_t const itf_protocol = tuh_hid_interface_protocol(dev_addr, instance);

#ifdef DH_DEBUG
    debug_print_report(dev_addr, instance, report, len);
#endif

    if (dev_addr > MAX_DEVICES || instance >= MAX_INTERFACES)
        return;

    hid_interface_t *iface = &global_state.iface[dev_addr-1][instance];

    /* Safeguard against memory corruption in case the number of instances exceeds our maximum */
    if (instance >= MAX_INTERFACES)
        return;

    /* Calculate a device index that distinguishes between different devices
       while staying within the bounds of MAX_DEVICES.

       Device index assignment:
       - 0: Primary keyboard (the one set in tuh_hid_mount_cb)
       - 1: Mouse devices
       - MAX_DEVICES-2: Secondary keyboards (e.g., wireless keyboard through unified dongle)
       - (dev_addr-1) % (MAX_DEVICES-1): Other devices

       Note: Slot MAX_DEVICES-1 is reserved for the remote device (used in handle_keyboard_uart_msg) */
    uint8_t device_idx;

    if (itf_protocol == HID_ITF_PROTOCOL_KEYBOARD) {
        if (dev_addr == global_state.kbd_dev_addr && instance == global_state.kbd_instance) {
            /* Primary keyboard */
            device_idx = 0;
        } else {
            /* Secondary keyboard (e.g., wireless keyboard through unified dongle) */
            device_idx = (MAX_DEVICES - 2);
        }
    } else if (itf_protocol == HID_ITF_PROTOCOL_MOUSE) {
        /* Mouse devices */
        device_idx = 1;
    } else {
        /* Other devices */
        device_idx = (dev_addr - 1) % (MAX_DEVICES - 1);
    }

    DEBUG_HID("Device addr=%d assigned device_idx=%d proto=%s",
              dev_addr, device_idx,
              itf_protocol == HID_ITF_PROTOCOL_KEYBOARD ? "KBD" :
              itf_protocol == HID_ITF_PROTOCOL_MOUSE ? "MOUSE" : "OTHER");

    if (iface->uses_report_id || itf_protocol == HID_ITF_PROTOCOL_NONE) {
        uint8_t report_id = 0;

        if (iface->uses_report_id)
            report_id = report[0];

        if (report_id < MAX_REPORTS) {
            process_report_f receiver = iface->report_handler[report_id];

            if (receiver != NULL)
                receiver((uint8_t *)report, len, device_idx, iface);
        }
    }
    else if (itf_protocol == HID_ITF_PROTOCOL_KEYBOARD) {
        process_keyboard_report((uint8_t *)report, len, device_idx, iface);
    }
    else if (itf_protocol == HID_ITF_PROTOCOL_MOUSE) {
        process_mouse_report((uint8_t *)report, len, device_idx, iface);
    }

    /* Continue requesting reports */
    tuh_hid_receive_report(dev_addr, instance);
}

/* Set protocol in a callback. This is tied to an interface, not a specific report ID */
void tuh_hid_set_protocol_complete_cb(uint8_t dev_addr, uint8_t idx, uint8_t protocol) {
    if (dev_addr > MAX_DEVICES || idx >= MAX_INTERFACES)
        return;

    hid_interface_t *iface = &global_state.iface[dev_addr-1][idx];
    iface->protocol = protocol;
}
