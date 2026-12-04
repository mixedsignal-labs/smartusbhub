# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Startup power and data settings and automatic restoration."""

from . import _capability_decoder as _capabilities
from . import logger
from ._command_lock import synchronized
from ._product_catalog import PRODUCT_CATALOG
from ._device_protocol import (
    CMD_GET_AUTO_RESTORE_STATUS, CMD_GET_DEFAULT_DATALINE_STATUS, CMD_GET_DEFAULT_POWER_MASK,
    CMD_GET_DEFAULT_POWER_STATUS, CMD_GET_DEFAULT_USB2_DATALINE_MASK,
    CMD_GET_DEFAULT_USB3_DATALINE_MASK, CMD_GET_DEFAULT_USB3_DATALINE_STATUS,
    CMD_SET_AUTO_RESTORE, CMD_SET_DEFAULT_DATALINE_STATUS, CMD_SET_DEFAULT_POWER_STATUS,
    CMD_SET_DEFAULT_USB3_DATALINE_STATUS, V3_FLAG_RESPONSE, V3_STATUS_OK,
)
from .errors import FeatureNotSupportedError, _warn_legacy_api


class _StartupSettings:
    """Startup power and data settings and automatic restoration."""

    # Power-on defaults and state restoration

    @synchronized
    def set_default_power_status(self, *channels, enable, status=None):
        """
        Set the power-on default power state for one or more channels.

        :param channels: Channels to configure.

        :param enable: 1 to apply a default power state, 0 to disable defaulting.

        :param status: Default state when enabled: 1 for ON, 0 for OFF (default 0).

        :returns: True if acknowledged, False otherwise.
        """
        if status is None:
            status = 0
        self.ack_events[CMD_SET_DEFAULT_POWER_STATUS].clear()
        self._send_packet(CMD_SET_DEFAULT_POWER_STATUS, channels, [enable, status])
        if self._wait_for_ack_with_recovery(CMD_SET_DEFAULT_POWER_STATUS):
            return True
        logger.error("set_default_power_status No ACK!")
        return False

    @synchronized
    def get_default_power_status(self, *channels):
        """
        Query the default power configuration for one or more channels.

        :param channels: Channels to query.

        :returns: Dict {channel: {"enabled", "value"}}, or None if no response.
        """
        return self._get_default_status(CMD_GET_DEFAULT_POWER_STATUS, channels,
                                        self.channel_default_power_flag,
                                        self.channel_default_power_status,
                                        CMD_GET_DEFAULT_POWER_MASK)

    @synchronized
    def set_default_usb2_dataline_status(self, *channels, enable, status=None):
        """
        Set the USB2 power-on default state; USB3 defaults are not changed.

        :param channels: Channels to configure.

        :param enable: 1 to apply a default data-line state, 0 to disable defaulting.

        :param status: Default state when enabled: 1 for connected, 0 for disconnected (default 0).

        :returns: True if acknowledged, False otherwise.
        """
        self._require_usb2_default_connection_setting()
        if status is None:
            status = 0
        self.ack_events[CMD_SET_DEFAULT_DATALINE_STATUS].clear()
        self._send_packet(CMD_SET_DEFAULT_DATALINE_STATUS, channels, [enable, status])
        if self._wait_for_ack_with_recovery(CMD_SET_DEFAULT_DATALINE_STATUS):
            return True
        logger.error("set_default_dataline_status No ACK!")
        return False

    @synchronized
    def get_default_usb2_dataline_status(self, *channels):
        """
        Query the USB2 default configuration; this does not report USB3 defaults.

        :param channels: Channels to query.

        :returns: Dict {channel: {"enabled", "value"}}, or None if no response.
        """
        self._require_usb2_default_connection_setting()
        return self._get_default_status(CMD_GET_DEFAULT_DATALINE_STATUS, channels,
                                        self.channel_default_dataline_flag,
                                        self.channel_default_dataline_status,
                                        CMD_GET_DEFAULT_USB2_DATALINE_MASK)

    @synchronized
    def set_default_usb3_dataline_status(self, *channels, enable, status=None):
        """Persist USB3 boot defaults; does not change current data GPIO.

        enable/status accept 0/1 or bool. Disabled entries revert to normal
        default (value=1). USB2-off and VBUS-off take precedence on restoration.
        Returns True only after firmware verifies persistence and echoes values.
        """
        if type(enable) not in (int, bool) or enable not in (0, 1):
            raise ValueError("enable must be 0 or 1")
        status = 0 if status is None else status
        if type(status) not in (int, bool) or status not in (0, 1):
            raise ValueError("status must be 0 or 1")
        result = self._default_usb3_exchange(CMD_SET_DEFAULT_USB3_DATALINE_STATUS,
                                           channels, int(enable), int(status))
        return bool(result and all(v == {"enabled": int(enable), "value": int(status) if enable else 1}
                                   for v in result.values()))

    @synchronized
    def get_default_usb3_dataline_status(self, *channels):
        """Query USB3 boot defaults: {channel: {enabled, value}}, None on failure."""
        document = self._control_fields()
        if document and document.get("device", {}).get("default_status_mask") is True:
            if document.get("device", {}).get("default_usb3_data") is not True:
                raise FeatureNotSupportedError("Device does not declare USB3 default configuration")
            return self._get_default_status(CMD_GET_DEFAULT_USB3_DATALINE_STATUS, channels,
                                            self.channel_default_usb3_data_flag,
                                            self.channel_default_usb3_data_status,
                                            CMD_GET_DEFAULT_USB3_DATALINE_MASK)
        return self._default_usb3_exchange(CMD_GET_DEFAULT_USB3_DATALINE_STATUS, channels)

    def set_default_dataline_status(self, *channels, enable, status=None):
        """Deprecated USB2-only alias; this does not configure USB3 defaults."""
        _warn_legacy_api('set_default_dataline_status()', 'set_default_usb2_dataline_status()')
        return self.set_default_usb2_dataline_status(*channels, enable=enable, status=status)

    def get_default_dataline_status(self, *channels):
        """Deprecated USB2-only alias."""
        _warn_legacy_api('get_default_dataline_status()', 'get_default_usb2_dataline_status()')
        return self.get_default_usb2_dataline_status(*channels)

    @synchronized
    def set_auto_restore(self, enable: bool):
        """
        Enable or disable the auto-restore feature.

        :param enable: True to enable auto-restore, False to disable.

        :returns: True if acknowledged, False otherwise.
        """
        self.ack_events[CMD_SET_AUTO_RESTORE].clear()
        self._send_packet(CMD_SET_AUTO_RESTORE, None, 1 if enable else 0)
        if self._wait_for_ack_with_recovery(CMD_SET_AUTO_RESTORE):
            return True
        logger.error("set_auto_restore No ACK!")
        return False

    @synchronized
    def get_auto_restore_status(self):
        """
        Query whether auto-restore is enabled.

        :returns: 1 if enabled, 0 if disabled, or None if no response.
        """
        ack_event = self.ack_events[CMD_GET_AUTO_RESTORE_STATUS]
        ack_event.clear()
        self._send_packet(CMD_GET_AUTO_RESTORE_STATUS, None, None)
        if ack_event.wait(self.com_timeout):
            return self.auto_restore_status
        logger.error("get_auto_restore_status No ACK!")
        return None

    def _store_default_status(self, channel, value, flag_dict, status_dict, label):
        """
        Cache default enable/value pairs for the channels in a frame.

        :param flag_dict: Destination dict for the enable flags.

        :param status_dict: Destination dict for the default values.

        :param label: Human-readable label for logging.
        """
        if isinstance(value, list) and len(value) == 2 and all(v in (0, 1) for v in value):
            enable, status = value
            for ch in self._convert_channel(channel):
                flag_dict[ch] = enable
                status_dict[ch] = status
                logger.debug(f"channel {ch} {'enable' if enable else 'disable'} default {label}, "
                             f"value: {'on' if status else 'off'}")
        else:
            logger.error(f"Invalid data for default {label} handler")

    def _get_default_status(self, cmd, channels, flags, values, mask_cmd):
        """Wait for all fresh default enable/value pairs, preserving partial results."""
        channels = self._resolve_channels(channels)
        available = self._resolve_channels(())
        if any(type(ch) is not int or ch not in available for ch in channels):
            raise ValueError("Invalid channel number")
        channels = tuple(dict.fromkeys(channels))
        device = (getattr(self, "_device_capabilities", None) or {}).get("device", {})
        aggregate = isinstance(device, dict) and device.get("default_status_mask") is True
        if (aggregate and not isinstance(self._device_capabilities, _capabilities._DeviceCapabilityFields)
                and mask_cmd == CMD_GET_DEFAULT_USB2_DATALINE_MASK
                and not self._check_feature_support("usb2_data_switch")):
            aggregate = False
        if aggregate and len(available) > 12:
            raise FeatureNotSupportedError("Aggregate default queries support up to 12 channels")
        if not aggregate and any(ch > 8 for ch in channels):
            raise FeatureNotSupportedError("Legacy default queries support channels 1 through 8")
        for ch in channels:
            flags.pop(ch, None)
            values.pop(ch, None)
        if aggregate:
            event = self.ack_events[mask_cmd]
            event.clear()
            self._send_packet(mask_cmd, None, 0)
            if not event.wait(self.com_timeout):
                logger.error("Default mask query 0x%02X timed out", mask_cmd)
                return None
        else:
            self._send_packet(cmd, channels, [0, 0])
            if not self._wait_for_channel_cache(flags, channels, additional_caches=(values,)):
                missing = [ch for ch in channels if ch not in flags or ch not in values]
                logger.error("Default query 0x%02X timed out, missing channels %s", cmd, missing)
        return {ch: {"enabled": flags[ch], "value": values[ch]}
                for ch in channels if ch in flags and ch in values} or None

    def _handle_default_status_mask(self, cmd, low, data):
        """Expand a 24-bit default configuration with two bits per channel."""
        if type(low) is not int or not isinstance(data, list) or len(data) != 2:
            return False
        channels = self._resolve_channels(())
        packed = low | (data[0] << 8) | (data[1] << 16)
        if not 1 <= len(channels) <= 12 or packed >> (2 * len(channels)):
            return False
        legacy_cmd, flags_name, values_name = self._DEFAULT_MASK_QUERIES[cmd]
        flags, values = getattr(self, flags_name), getattr(self, values_name)
        flags.update({ch: (packed >> (2 * (ch - 1))) & 1 for ch in channels})
        values.update({ch: (packed >> (2 * (ch - 1) + 1)) & 1 for ch in channels})
        if cmd == CMD_GET_DEFAULT_USB3_DATALINE_MASK:
            # Current USB3 callback consumers use the old V3 payload shape.
            # That interface addresses up to eight channels.
            if len(channels) <= 8:
                payload = bytes([(1 << len(channels)) - 1,
                                 sum(flags[ch] << (ch - 1) for ch in channels),
                                 sum(values[ch] << (ch - 1) for ch in channels)])
                self._invoke_callback(legacy_cmd, 0, {
                    "v3": True, "stream": False, "payload": payload,
                    "request_id": 0, "status": V3_STATUS_OK,
                    "flags": V3_FLAG_RESPONSE, "transport": "v2",
                })
        else:
            for ch in channels:
                self._invoke_callback(legacy_cmd, 1 << (ch - 1), [flags[ch], values[ch]])
        return True

    def _require_usb2_default_connection_setting(self):
        declaration = getattr(self, "_device_capabilities", None) or {}
        setting = declaration.get("device", {}).get("default_data")
        if type(setting) is bool:
            if setting:
                return
        elif self._check_feature_support("usb2_data_switch"):
            return
        product_info = PRODUCT_CATALOG.get(self.product_type)
        product_name = product_info["name"] if product_info else f"Unknown({self.product_type!r})"
        raise FeatureNotSupportedError(
            f"Device {product_name} does not support configuring the default USB2 data connection.")

    def _default_usb3_exchange(self, cmd, channels, enable=None, status=None):
        document = self._control_fields()
        if not document or document.get("device", {}).get("default_usb3_data") is not True:
            raise FeatureNotSupportedError("Device does not declare USB3 default configuration")
        channels = self._resolve_channels(channels)
        if any(type(ch) is not int or ch < 1 or ch > self.max_channels for ch in channels):
            raise ValueError("Invalid channel number")
        mask = self._channel_mask(channels)
        payload = bytes([mask]) if enable is None else bytes([mask, enable, status])
        event = self.ack_events[cmd]
        event.clear()
        self._default_usb3_reply = None
        self._send_v3_packet(cmd, payload)
        if not event.wait(max(1.0, self.com_timeout)):
            return None
        p = self._default_usb3_reply
        if self._last_v3_status.get(cmd) != V3_STATUS_OK or not p or p[0] != mask:
            return None
        return {ch: {"enabled": int(bool(p[1] & (1 << (ch - 1)))),
                     "value": int(bool(p[2] & (1 << (ch - 1))))} for ch in channels}

    def _handle_default_usb3_response(self, channel, value):
        if isinstance(value, dict) and value.get("v3") and not value.get("stream"):
            p = value.get("payload", b"")
            if len(p) == 3 and p[0] and not ((p[1] | p[2]) & ~p[0]):
                self._default_usb3_reply = bytes(p)

    def _handle_set_default_power_status(self, channel, value):
        """Cache default power status from a set ACK."""
        self._store_default_status(channel, value, self.channel_default_power_flag,
                                   self.channel_default_power_status, "power status")

    def _handle_get_default_power_status(self, channel, value):
        """Cache default power status from a get reply."""
        self._store_default_status(channel, value, self.channel_default_power_flag,
                                   self.channel_default_power_status, "power status")

    def _handle_set_default_dataline_status(self, channel, value):
        """Cache default data-line status from a set ACK."""
        self._store_default_status(channel, value, self.channel_default_dataline_flag,
                                   self.channel_default_dataline_status, "dataline status")

    def _handle_get_default_dataline_status(self, channel, value):
        """Cache default data-line status from a get reply."""
        self._store_default_status(channel, value, self.channel_default_dataline_flag,
                                   self.channel_default_dataline_status, "dataline status")

    def _handle_set_auto_restore(self, channel, value):
        """Handle a set-auto-restore ACK (no state change)."""
        logger.debug("set_auto_restore ACK")

    def _handle_get_auto_restore_status(self, channel, value):
        """Cache auto-restore state from a status reply."""
        self.auto_restore_status = value
