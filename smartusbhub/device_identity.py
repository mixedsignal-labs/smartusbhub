# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Product identification, versions and factory-issued device identity."""

import re
import time

import serial

from . import logger
from ._command_lock import synchronized
from ._product_catalog import PRODUCT_CATALOG, PRODUCT_TYPE_TABLE, _LEGACY_PRODUCT_CAPABILITIES
from ._device_protocol import (
    CMD_GET_FIRMWARE_VERSION, CMD_GET_HARDWARE_VERSION,
    CMD_GET_MAX_CHANNELS, CMD_GET_PRODUCT_TYPE, CMD_GET_SERIAL_NO,
    OPERATE_MODE_INTERLOCK, OPERATE_MODE_NORMAL, SUBTYPE_ADC, SUBTYPE_ETH, V3_HEADER_LEN,
    V3_LEGACY_HEADER_LEN, V3_STATUS_INVALID_ARGUMENT, V3_STATUS_NOT_READY,
    V3_STATUS_UNSUPPORTED_COMMAND, V3_STATUS_UNSUPPORTED_FEATURE,
)


class _DeviceIdentity:
    """Product identification, versions and factory-issued device identity."""

    def _is_legacy_v1_firmware(self):
        """
        Return True when the firmware-version reply used the legacy V1 shape.

        V1 firmware reports only the minor version in the value byte and leaves
        the channel byte at zero. Newer firmware uses the channel byte as a
        major-version field, so this check does not need unsupported-command
        timeouts.
        """
        return (self.firmware_version_major == 1 and
                getattr(self, "_v3_header_len", V3_LEGACY_HEADER_LEN) != V3_HEADER_LEN)

    # Device identity and versions

    def get_device_info(self):
        """
        Read and cache the hub's identity and configuration.

        Critical items (versions, operate mode, ...) are retried for up to ~10 s
        each to tolerate a device that is still initializing. Optional items not
        supported by older firmware are treated as unavailable.

        :returns: Dict describing the hub (id, address, versions, product, mode, ...).
        """
        logger.info("Reading device info (retrying up to 10s per critical item)...")

        if self._retry_get_info(self.get_hardware_version, "hardware_version") is None:
            self.hardware_version = None
            self.revision = None
        self.firmware_version = self._retry_get_info(self.get_firmware_version, "firmware_version")
        self._negotiate_v3_protocol()
        self._query_device_capabilities()

        if self._is_legacy_v1_firmware():
            self.product_type = 0x00
            product_info = PRODUCT_CATALOG.get(self.product_type)
            self.max_channels = product_info["channels"] if product_info is not None else 4
            self.serial_no = "N/A"
            self.device_alias = ""
            logger.info("Legacy V1 firmware detected; using HBP_USB2_4CH defaults "
                        "without probing newer identity commands")
        else:
            self.product_type = self.get_product_type()
            if self.product_type is None and self.capabilities_source == "legacy":
                self.product_type = 0x00
                logger.info("CMD_GET_PRODUCT_TYPE unsupported; defaulting to HBP_USB2_4CH")

            product_info = PRODUCT_CATALOG.get(self.product_type)
            # Optional on old firmware: infer channel count from the product type.
            self.max_channels = self.get_max_channels()
            if self.max_channels is None or self.max_channels == 0xFF:
                declared_channels = (getattr(self, "_device_capabilities", None) or {}).get("channels")
                if declared_channels:
                    self.max_channels = declared_channels
                elif product_info is not None and self.capabilities_source == "legacy":
                    self.max_channels = product_info["channels"]
                    logger.info(f"CMD_GET_MAX_CHANNELS unsupported; inferring "
                                f"max_channels={self.max_channels} from {product_info['name']}")

            self.serial_no = self.get_serial_no()  # optional
            self.device_alias = self.get_device_alias() or ""

        product_info = PRODUCT_CATALOG.get(self.product_type)
        if self.capabilities_source != "legacy":
            self.com_timeout = 0.5
        elif product_info is not None:
            self.com_timeout = max(0.5 if self._tcp_transport else 0.0, _LEGACY_PRODUCT_CAPABILITIES.get(self.product_type, {}).get("ack_timeout", 0.1))
            logger.info(f"ACK timeout set to {self.com_timeout}s for {product_info['name']}")

        self.operate_mode = self._retry_get_info(self.get_operate_mode, "operate_mode")
        caps = self._get_capabilities()
        diagnostics = caps.get("device", {}).get("diagnostics", {})
        if isinstance(diagnostics, dict) and type(diagnostics.get("reset_flags")) is int:
            logger.info("Device reset flags=0x%08X uptime_ms=%s",
                        diagnostics["reset_flags"], diagnostics.get("uptime_ms"))
        self.auto_restore_status = (self._retry_get_info(self.get_auto_restore_status, "auto_restore_status")
                                    if caps["auto_restore"]["supported"] is not False else None)
        self.button_control_status = (self._retry_get_info(self.get_button_control_status, "button_control_status")
                                      if caps["button_control"]["supported"] is not False else None)
        self.device_address = self._retry_get_info(self.get_device_address, "device_address")

        # Warm the default-state caches for every channel (best effort).
        n = self.max_channels
        channels = tuple(range(1, n + 1)) if isinstance(n, int) and 1 <= n <= 16 else ()
        if channels:
            self.get_default_power_status(*channels)
            if self._get_capabilities()["usb2_data_switch"].get("supported") is True:
                self.get_default_usb2_dataline_status(*channels)

        product_type_name = self._declared_model() or (product_info["name"] if product_info is not None
                             else (f"Unknown({self.product_type})" if self.product_type is not None else "N/A"))
        hub_info = {
            "id": self.port.split("/")[-1],
            "address": self.device_address,
            "hardware_version": self.hardware_version,
            "revision": self.revision,
            "firmware_version": self.firmware_version,
            "firmware_version_major": self.firmware_version_major,
            "firmware_version_minor": self.firmware_version_minor,
            "product_type": product_type_name,
            "product_type_id": self.product_type,
            "subtype": self.get_product_subtype(),
            "max_channels": self.max_channels if self.max_channels is not None else "N/A",
            "serial_no": self.serial_no if self.serial_no else "N/A",
            "device_alias": self.device_alias,
            "operate_mode": ("normal" if self.operate_mode == 0
                             else "interlock" if self.operate_mode == 1 else "N/A"),
            "auto_restore": "enabled" if self.auto_restore_status == 1 else "disabled",
            "button_control_status": "enabled" if self.button_control_status == 1 else "disabled",
        }

        protocol = self.get_protocol_info()
        hub_info.update(protocol_version=protocol["version"], protocol_version_source=protocol["source"],
                        firmware_update_recommended=protocol["update_recommended"],
                        firmware_update_message=protocol["message"])
        if self.operate_mode is None:
            logger.error("Failed to get operate mode after retries - this is critical!")
        for name in ("hardware_version", "firmware_version", "product_type",
                     "max_channels", "serial_no"):
            if getattr(self, name) is None:
                logger.warning(f"Failed to get {name} after retries")
        return hub_info

    @staticmethod
    def get_product_info(product_type_id):
        """
        Look up product metadata and deprecated legacy capability fields.

        For a connected device use get_capability() to read the MCU declaration.

        :param product_type_id: Product-type ID (see ``PRODUCT_TYPE_TABLE``).

        :returns: The product-info dict, or None if the ID is unknown.
        """
        return PRODUCT_TYPE_TABLE.get(product_type_id)

    @synchronized
    def get_product_type(self):
        """
        Query the product-type ID.

        Optional command: older firmware does not respond, in which case None is
        returned (logged at debug level, not as an error).

        :returns: The product-type ID, or None if unsupported/no response.
        """
        ack_event = self.ack_events[CMD_GET_PRODUCT_TYPE]
        ack_event.clear()
        self._send_packet(CMD_GET_PRODUCT_TYPE, None, None)
        if ack_event.wait(self.com_timeout):
            return self.product_type
        logger.debug("get_product_type No ACK (may be old firmware)")
        return None

    def get_product_subtype(self):
        """Return the cached configuration bitmask, or None if undeclared.

        SUBTYPE_NONE (0x00) is standard; SUBTYPE_ADC (0x01) indicates an
        external high-precision ADC; SUBTYPE_ETH (0x02) indicates Ethernet.
        Both flags combine to 0x03. Check for None before testing flags with
        ``subtype & SUBTYPE_ADC`` / ``subtype & SUBTYPE_ETH``. Unknown bits
        are retained. Internal MCU ADC does not set SUBTYPE_ADC.
        """
        value = (getattr(self, "_device_capabilities", None) or {}).get("subtype")
        return value if type(value) is int and 0 <= value <= 0xFF else None

    @synchronized
    def get_product_name(self):
        """
        Get the product name for the connected device.

        :returns: The product name (e.g. "HBP_USB2_4CH"), an "Unknown(...)" string, or None if the product type is unavailable.
        """
        if self.product_type is None:
            self.product_type = self.get_product_type()
        if self.product_type is None:
            return None
        product_info = PRODUCT_CATALOG.get(self.product_type)
        return self._declared_model() or (product_info["name"] if product_info is not None else f"Unknown({self.product_type:#02x})")

    @synchronized
    def get_hardware_version(self):
        """
        Query the hardware version.

        :returns: A dictionary with integer hardware_version and revision fields, or None on timeout.
        """
        ack_event = self.ack_events[CMD_GET_HARDWARE_VERSION]
        ack_event.clear()
        self._send_packet(CMD_GET_HARDWARE_VERSION, None, None)
        if ack_event.wait(self.com_timeout):
            return {"hardware_version": self.hardware_version, "revision": self.revision}
        logger.error("get_hardware_version No ACK!")
        return None

    @synchronized
    def get_firmware_version(self):
        """
        Query the firmware version.

        :returns: The firmware version, or None if no response.
        """
        ack_event = self.ack_events[CMD_GET_FIRMWARE_VERSION]
        ack_event.clear()
        self._send_packet(CMD_GET_FIRMWARE_VERSION, None, None)
        if ack_event.wait(self.com_timeout):
            return self.firmware_version
        logger.error("get_firmware_version No ACK!")
        return None

    def get_firmware_version_major(self):
        """
        Return the cached firmware major version, querying the device if needed.

        Older firmware replies only with the minor version byte; those devices
        are treated as major version 1 for backward compatibility.
        """
        if self.firmware_version_major is None:
            self.get_firmware_version()
        return self.firmware_version_major

    def get_firmware_version_string(self):
        """Format the cached firmware version for display.

        Returns ``V<major>.<minor>`` without zero padding, or ``V1.0.0`` for
        the first public USB3 release. Returns "Unknown" when unavailable.
        """
        major = self.firmware_version_major if self.firmware_version_major is not None else 1
        minor = self.firmware_version_minor
        if minor is None:
            minor = self.firmware_version
        if minor is None:
            return "Unknown"
        # USB3 first public release: the existing wire header carries major/minor;
        # patch zero is implicit and does not change the DFU header layout.
        if self.product_type == 0x04 and major == 1 and minor == 0 and not self._is_legacy_v1_firmware():
            return "V1.0.0"
        return f"V{major}.{minor}"

    @synchronized
    def get_max_channels(self):
        """
        Query the maximum channel count.

        Optional command: older firmware does not respond, in which case None is
        returned (logged at debug level, not as an error).

        :returns: The maximum channel count, or None if unsupported/no response.
        """
        ack_event = self.ack_events[CMD_GET_MAX_CHANNELS]
        ack_event.clear()
        self._send_packet(CMD_GET_MAX_CHANNELS, None, None)
        if ack_event.wait(self.com_timeout):
            return self.max_channels
        logger.debug("get_max_channels No ACK (may be old firmware)")
        return None

    @synchronized
    def get_serial_no(self):
        """
        Query the device serial number.

        :returns: The serial-number string ("N/A" if unavailable), or None if no response.
        """
        if self._is_legacy_v1_firmware():
            self.serial_no = self.serial_no or "N/A"
            return self.serial_no

        ack_event = self.ack_events[CMD_GET_SERIAL_NO]
        ack_event.clear()
        self.serial_no = None
        self._send_packet(CMD_GET_SERIAL_NO, None, None)
        if ack_event.wait(self.com_timeout):
            deadline = time.time() + max(0.2, self.com_timeout)
            while self.serial_no is None and time.time() < deadline:
                time.sleep(0.01)
            return self.serial_no
        logger.debug("get_serial_no No ACK (may be old firmware)")
        return None

    def _retry_get_info(self, get_func, info_name, max_retry_time=10.0):
        """
        Repeatedly call a getter until it returns non-None or the deadline passes.

        :param get_func: Zero-argument getter to retry.

        :param info_name: Label used in log messages.

        :param max_retry_time: Maximum total retry time in seconds.

        :returns: The retrieved value, or None on timeout.
        """
        start_time = time.time()
        retry_count = 0
        while True:
            result = get_func()
            if result is not None:
                logger.debug(f"{info_name} retrieved after {retry_count} retries, "
                             f"{time.time() - start_time:.2f}s")
                return result

            elapsed = time.time() - start_time
            if elapsed >= max_retry_time:
                logger.error(f"{info_name} failed after {retry_count} retries, "
                             f"{elapsed:.2f}s - giving up")
                return None

            retry_count += 1
            # Back off gradually: fast at first, then slower.
            if retry_count <= 3:
                time.sleep(0.05)
            elif retry_count <= 10:
                time.sleep(0.1)
            else:
                time.sleep(0.2)

    def _declared_model(self):
        document = getattr(self, "_device_capabilities", None) or {}
        model = document.get("model")
        subtype = self.get_product_subtype()
        product = PRODUCT_CATALOG.get(self.product_type)
        if subtype is not None and product:
            if subtype & ~(SUBTYPE_ADC | SUBTYPE_ETH):
                return model if isinstance(model, str) and model else None
            base = product["name"]
            if base.endswith("_ADC"):
                base = base[:-4]
            return (base + ("_ADC" if subtype & SUBTYPE_ADC else "")
                    + ("_ETH" if subtype & SUBTYPE_ETH else ""))
        # Earlier capability documents declare the USB3 model without a mask.
        if self.product_type == 0x04 and model in ("HBP_USB3_4CH", "HBP_USB3_4CH_ADC"):
            return model
        return None

    def _handle_firmware_version(self, channel, value):
        """Cache the firmware version from a reply."""
        if isinstance(channel, int) and channel > 0:
            self.firmware_version_major = channel
            self.firmware_version_minor = value
        else:
            self.firmware_version_major = 1
            self.firmware_version_minor = value
        self.firmware_version = value

    def _handle_hardware_version(self, channel, value):
        """Cache the hardware version from a reply."""
        self.hardware_version = value
        self.revision = channel

    def _handle_product_type(self, channel, value):
        """Cache the product type from a reply."""
        self.product_type = value

    def _handle_get_max_channels(self, channel, value):
        """
        Cache the maximum channel count, inferring from product type if unsupported.

        Firmware that does not support the command replies with 0xFF; in that case
        the channel count is inferred from ``PRODUCT_TYPE_TABLE`` when possible.
        """
        if value == 0xFF or value > 16:
            logger.warning(f"Suspicious max_channels value: {value} (0x{value:02X}); "
                           f"the device may not support this command.")
            remote_channels = (getattr(self, "_device_capabilities", None) or {}).get("channels")
            if isinstance(remote_channels, int) and remote_channels > 0:
                self.max_channels = remote_channels
                return
            if value == 0xFF and self.product_type is not None and self.capabilities_source == "legacy":
                product_info = PRODUCT_CATALOG.get(self.product_type)
                if product_info is not None:
                    self.max_channels = product_info["channels"]
                    logger.info(f"Inferring max_channels={self.max_channels} "
                                f"from product type {product_info['name']}")
                    return
        self.max_channels = value

    def _handle_serial_no(self, channel, value):
        """
        Cache the serial number from a reply.

        New firmware replies with a V1 ACK whose value is the ASCII length, then
        a V3 payload containing the full serial string. Older firmware may only
        send the V1 ACK, so keep a graceful "N/A" fallback.
        """
        if isinstance(value, dict) and value.get("v3"):
            payload = value.get("payload", b"")
            try:
                serial = bytes(payload).decode("ascii", errors="ignore").strip("\x00 \r\n\t")
            except Exception:
                serial = ""
            self.serial_no = serial or "N/A"
            return
        if isinstance(value, int) and value == 0:
            self.serial_no = "N/A"

    # Factory identity and production records
