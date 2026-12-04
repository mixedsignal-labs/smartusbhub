# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Device controls, address, alias, diagnostics and reset."""

import time

from . import logger
from ._command_lock import synchronized
from ._device_protocol import (
    CMD_FACTORY_RESET, CMD_GET_BUTTON_CONTROL_STATUS, CMD_GET_DEBUG_TEMPERATURE,
    CMD_GET_DEVICE_ADDRESS, CMD_GET_DEVICE_ALIAS, CMD_IDENTIFY_DEVICE, CMD_REBOOT_MCU,
    CMD_RESET_HUB, CMD_SET_BUTTON_CONTROL, CMD_SET_DEBUG_LOG_ENABLE, CMD_SET_DEVICE_ADDRESS,
    CMD_SET_DEVICE_ALIAS, V3_STATUS_OK,
)
from .errors import FeatureNotSupportedError


class _DeviceControl:
    """Device controls, address, alias, diagnostics and reset."""

    @synchronized
    def reset_hub(self):
        """Reset only the USB data Hub; attached USB devices disconnect.

        MCU/CMD and port power policies are not reset. Hub volatile chip
        configuration returns to reset/OTP defaults. Requires firmware declaring
        device.reset_hub=true; older firmware is never probed destructively.
        """
        document = self._control_fields()
        if not document or document.get("device", {}).get("reset_hub") is not True:
            raise FeatureNotSupportedError("Device does not declare Hub reset support")
        event = self.ack_events[CMD_RESET_HUB]
        event.clear()
        self._send_v3_packet(CMD_RESET_HUB)
        return bool(event.wait(max(2.0, self.com_timeout)) and
                    self._last_v3_status.get(CMD_RESET_HUB) == V3_STATUS_OK)

    # Device settings, names and diagnostics

    @synchronized
    def set_button_control(self, enable: bool):
        """
        Enable or disable the hub's physical buttons.

        :param enable: True to enable buttons, False to disable.

        :returns: True if acknowledged, False otherwise.
        """
        self.ack_events[CMD_SET_BUTTON_CONTROL].clear()
        self._send_packet(CMD_SET_BUTTON_CONTROL, None, 1 if enable else 0)
        if self._wait_for_ack_with_recovery(CMD_SET_BUTTON_CONTROL):
            return True
        logger.error("set_button_control No ACK!")
        return False

    @synchronized
    def get_button_control_status(self):
        """
        Query whether the hub's physical buttons are enabled.

        :returns: 1 if enabled, 0 if disabled, or None if no response.
        """
        ack_event = self.ack_events[CMD_GET_BUTTON_CONTROL_STATUS]
        ack_event.clear()
        self._send_packet(CMD_GET_BUTTON_CONTROL_STATUS, None, None)
        if ack_event.wait(self.com_timeout):
            return self.button_control_status
        logger.error("get_button_control_status No ACK!")
        return None

    @synchronized
    def set_device_address(self, address: int):
        """
        Set the 16-bit device address.

        :param address: Address in the range 0x0000 - 0xFFFF.

        :returns: True if acknowledged, False otherwise.

        :raises ValueError: If the address is out of range.
        """
        if not (0 <= address <= 0xFFFF):
            raise ValueError("Address must be between 0x0000 and 0xFFFF")
        lsb = address & 0xFF
        msb = (address >> 8) & 0xFF
        ack_event = self.ack_events[CMD_SET_DEVICE_ADDRESS]
        ack_event.clear()
        self._device_address_reply = None
        self._send_packet(CMD_SET_DEVICE_ADDRESS, msb, lsb)
        if ack_event.wait(self.com_timeout) and self._device_address_reply == address:
            self.device_address = address
            return True
        logger.error("set_device_address No ACK!")
        return False

    @synchronized
    def get_device_address(self):
        """
        Query the current device address.

        :returns: The 16-bit device address, or None if no response.
        """
        ack_event = self.ack_events[CMD_GET_DEVICE_ADDRESS]
        ack_event.clear()
        self._send_packet(CMD_GET_DEVICE_ADDRESS, None, None)
        if ack_event.wait(self.com_timeout):
            return self.device_address
        logger.error("get_device_address No ACK!")
        return None

    @synchronized
    def set_device_alias(self, alias):
        """
        Store a custom device alias in the device.

        Empty aliases clear the custom alias. Alias is UTF-8, up to 15 bytes.

        :returns: True if acknowledged, False otherwise.
        """
        ack_event = self.ack_events[CMD_SET_DEVICE_ALIAS]
        ack_event.clear()
        self._send_v3_packet(CMD_SET_DEVICE_ALIAS, self._encode_device_alias(alias))
        if ack_event.wait(max(0.2, self.com_timeout)):
            return True
        logger.error("set_device_alias No ACK!")
        return False

    @synchronized
    def get_device_alias(self):
        """
        Query the custom device alias.

        :returns: Alias string, or "" if unset or no response is received.
        """
        ack_event = self.ack_events[CMD_GET_DEVICE_ALIAS]
        ack_event.clear()
        self.device_alias = ""
        self._send_v3_packet(CMD_GET_DEVICE_ALIAS, b"")
        if ack_event.wait(max(0.2, self.com_timeout)):
            return self.device_alias or ""
        logger.debug("get_device_alias No ACK (may be old firmware)")
        return ""

    @synchronized
    def identify_device(self):
        """
        Blink the device status LED quickly for a few seconds.

        :returns: True if acknowledged, False otherwise.
        """
        ack_event = self.ack_events[CMD_IDENTIFY_DEVICE]
        ack_event.clear()
        self._send_packet(CMD_IDENTIFY_DEVICE, None, None)
        if ack_event.wait(self.com_timeout):
            return True
        logger.error("identify_device No ACK!")
        return False

    def set_debug_log_enabled(self, enabled):
        """Subscribe/unsubscribe to MCU-pushed V3 log frames (0x24, STREAM).

        Reply to 0x26 is delivered through register_callback; no ACK recovery.
        Call once per connection and disable before closing the session.
        """
        self._send_v3_packet(CMD_SET_DEBUG_LOG_ENABLE, bytes([bool(enabled)]))

    def request_board_temperature(self):
        """Request board temperature asynchronously; no temperature is returned.

        Register a CMD_GET_DEBUG_TEMPERATURE callback before requesting.
        Logs arrive independently; this request does not enable logging.
        """
        self._send_v3_packet(CMD_GET_DEBUG_TEMPERATURE, b"")

    @synchronized
    def reboot_mcu(self):
        """
        Reboot the device MCU.

        The MCU reboots ~100 ms after acknowledging, so the connection is lost and
        the device must typically be reconnected afterwards.

        :returns: True if the reboot command was acknowledged, False otherwise.
        """
        ack_event = self.ack_events[CMD_REBOOT_MCU]
        ack_event.clear()
        # Catch an ACK that may already be in flight.
        time.sleep(0.001)
        if ack_event.is_set():
            ack_event.clear()
            return True

        self._send_packet(CMD_REBOOT_MCU, None, None)
        # Longer timeout: the MCU delays ~100 ms after the ACK before rebooting.
        if ack_event.wait(0.2):
            return True
        logger.error("reboot_mcu No ACK!")
        return False

    @synchronized
    def factory_reset(self):
        """
        Reset the device to factory settings.

        :returns: True if acknowledged, False otherwise.
        """
        ack_event = self.ack_events[CMD_FACTORY_RESET]
        ack_event.clear()
        self._send_packet(CMD_FACTORY_RESET, None, None)
        if ack_event.wait(self.com_timeout):
            return True
        logger.error("factory_reset No ACK!")
        return False

    def _handle_get_button_control(self, channel, value):
        """Cache button-control state from a status reply."""
        self.button_control_status = value

    def _handle_set_button_control(self, channel, value):
        """Handle a set-button-control ACK (no state change)."""
        logger.debug("set_button_control ACK")

    def _handle_set_device_address(self, channel, value):
        """Cache the echoed address so the setter can verify its ACK."""
        self._device_address_reply = (channel << 8) | value
        logger.debug("set_device_address ACK")

    def _handle_get_device_address(self, channel, value):
        """Cache the device address from a reply (channel = MSB, value = LSB)."""
        self.device_address = (channel << 8) | value
        logger.debug(f"device address: {self.device_address}")

    def _handle_device_alias(self, channel, value):
        """Cache the device alias from a V3 response."""
        if not (isinstance(value, dict) and value.get("v3")):
            logger.debug("device_alias ACK without V3 payload")
            return
        payload = bytes(value.get("payload", b""))
        try:
            alias = payload.decode("utf-8", errors="ignore").strip("\x00 \r\n\t")
        except Exception:
            alias = ""
        self.device_alias = alias

    def _handle_identify_device(self, channel, value):
        """Handle an identify-device ACK (LED blink started on device)."""
        logger.debug("identify_device ACK")

    def _handle_reboot_mcu(self, channel, value):
        """Handle a reboot-MCU ACK (no state change)."""
        logger.debug("reboot_mcu ACK")

    def _handle_factory_reset(self, channel, value):
        """Handle a factory-reset ACK (no state change)."""
        logger.debug("factory_reset ACK")
