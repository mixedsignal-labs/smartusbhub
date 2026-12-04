# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Port power, data lines, upstream selection, labels and BC1.2 charging."""

import time

from . import logger
from ._command_lock import synchronized
from ._product_catalog import PRODUCT_CATALOG
from ._device_protocol import (
    CMD_BC12, CMD_GET_CHANNEL_CHARGE_MODE, CMD_GET_CHANNEL_NAME, CMD_GET_CHANNEL_POWER_MASK,
    CMD_GET_CHANNEL_USB2_DATALINE_MASK, CMD_GET_CHANNEL_USB3_DATALINE_MASK,
    CMD_GET_OPERATE_MODE, CMD_GET_UPSTREAM_HOST, CMD_REPORT_PORT_LINK,
    CMD_SET_CHANNEL_DATALINE, CMD_SET_CHANNEL_KEEP_CONNECTION, CMD_SET_CHANNEL_MAIN_POWER,
    CMD_SET_CHANNEL_NAME, CMD_SET_CHANNEL_POWER, CMD_SET_CHANNEL_POWER_INTERLOCK,
    CMD_SET_CHANNEL_USB3_DATALINE, CMD_SET_OPERATE_MODE, CMD_SET_UPSTREAM_HOST, V3_STATUS_OK,
)
from .errors import FeatureNotSupportedError, _warn_legacy_api


class _PortControl:
    """Port power, data lines, upstream selection, labels and BC1.2 charging."""

    # Channel selection and status queries

    def get_channels(self):
        """
        Return all valid 1-based channel numbers for the connected product.

        Uses the cached count, then CMD_GET_MAX_CHANNELS or the device declaration.
        Only legacy firmware falls back to the product table.

        :returns: Tuple such as (1, 2, 3, 4).

        :raises RuntimeError: If the count cannot be resolved.
        """
        n = self.max_channels
        if not isinstance(n, int) or n <= 0 or n == 0xFF:
            n = self.get_max_channels()
        if not isinstance(n, int) or n <= 0 or n == 0xFF:
            declared_channels = (getattr(self, "_device_capabilities", None) or {}).get("channels")
            product_info = PRODUCT_CATALOG.get(self.product_type)
            n = declared_channels or (product_info["channels"] if product_info and self.capabilities_source == "legacy" else None)
        if not isinstance(n, int) or n <= 0 or n == 0xFF:
            raise RuntimeError(f"Cannot determine max channel count: {n!r}")
        return tuple(range(1, n + 1))

    def _channel_mask(self, channels):
        """Validate and pack the eight-bit channel field without duplicate carries."""
        maximum = getattr(self, "max_channels", None)
        maximum = min(maximum, 8) if type(maximum) is int and maximum > 0 else 8
        mask = 0
        for channel in channels:
            if type(channel) is not int or not 1 <= channel <= maximum:
                raise ValueError("Invalid channel for eight-bit channel mask")
            mask |= 1 << (channel - 1)
        return mask

    def _resolve_channels(self, channels):
        """
        Normalize a variadic channel argument, defaulting to all channels.

        Accepts either separate channel arguments or a single iterable. When empty,
        uses ``max_channels`` or the device's declared count. Only legacy firmware
        falls back to the product table or 7.

        :param channels: The variadic channels tuple as received by a public method.

        :returns: A tuple of 1-based channel numbers.
        """
        if len(channels) == 1 and isinstance(channels[0], (list, tuple, set)):
            channels = tuple(channels[0])
        if not channels:
            n = self.max_channels
            if not isinstance(n, int) or n <= 0 or n == 0xFF:
                declared = (getattr(self, "_device_capabilities", None) or {}).get("channels")
                product_info = PRODUCT_CATALOG.get(self.product_type)
                if declared:
                    n = declared
                elif self.capabilities_source == "legacy":
                    n = product_info["channels"] if product_info else 7
                else:
                    raise RuntimeError("Device did not declare a channel count")
            channels = tuple(range(1, n + 1))
        return channels

    def _filter_channel_dict(self, source, channels):
        """
        Build a result dict copy from a cached per-channel state dict.

        :param source: Source dict keyed by channel number.

        :param channels: Channels to include; empty means all keys in ``source.``

        :returns: A new dict containing only the requested, known channels.
        """
        if channels:
            return {ch: source[ch] for ch in channels if ch in source}
        return dict(source)

    def _get_channel_status(self, mask_cmd, channels):
        """Use declared aggregate queries, otherwise collect fresh legacy replies."""
        channels = self._resolve_channels(channels)
        available = self._resolve_channels(())
        if any(type(ch) is not int or ch not in available for ch in channels):
            raise ValueError("Invalid channel number")
        channels = tuple(dict.fromkeys(channels))
        legacy_cmd, cache_name = self._STATUS_MASK_QUERIES[mask_cmd]
        cache = getattr(self, cache_name)
        aggregate = (getattr(self, "_device_capabilities", None) or {}).get("channel_status_mask") is True
        if not aggregate and any(ch > 8 for ch in channels):
            raise FeatureNotSupportedError("Legacy status queries support channels 1 through 8")
        for ch in channels:
            cache.pop(ch, None)
        if aggregate:
            event = self.ack_events[mask_cmd]
            event.clear()
            self._send_packet(mask_cmd, None, 0)
            if not event.wait(self.com_timeout):
                logger.error("Status mask query 0x%02X timed out", mask_cmd)
                return None
        else:
            self._send_packet(legacy_cmd, channels)
            if not self._wait_for_channel_cache(cache, channels):
                missing = [ch for ch in channels if ch not in cache]
                logger.error("Status query 0x%02X timed out, missing channels %s", legacy_cmd, missing)
        return self._filter_channel_dict(cache, channels) or None

    def _handle_channel_status_mask(self, cmd, low, high):
        """Expand a validated whole-device V1 mask and preserve status callbacks."""
        if type(low) is not int or type(high) is not int:
            return False
        channels = self._resolve_channels(())
        count = len(channels)
        mask = low | (high << 8)
        if not 1 <= count <= 16 or mask & ~((1 << count) - 1):
            return False
        legacy_cmd, cache_name = self._STATUS_MASK_QUERIES[cmd]
        values = {ch: (mask >> (ch - 1)) & 1 for ch in channels}
        getattr(self, cache_name).update(values)
        for ch, state in values.items():
            self._invoke_callback(legacy_cmd, 1 << (ch - 1), state)
        return True

    def _wait_for_channel_cache(self, cache, channels, timeout=None, additional_caches=()):
        """
        Block until every channel in ``channels`` is present in ``cache``, or timeout.

        The receiver notifies ``_frame_condition`` after each frame. Callers must
        remove existing entries for these channels before sending the query.
        Legacy V1/V2 replies have no request ID, so a late reply from an earlier
        query can still populate the cache.

        :param cache: Per-channel state dict the receive thread populates.

        :param channels: Channels that must all be present.

        :param timeout: Max wait in seconds; defaults to ``self.com_timeout``.

        :param additional_caches: Other per-channel dictionaries that must also
            contain every requested channel (e.g. default enable/value pairs).

        :returns: True if all channels arrived, False on timeout.
        """
        if timeout is None:
            timeout = self.com_timeout
        deadline = time.monotonic() + timeout
        with self._frame_condition:
            while not all(ch in current for current in (cache,) + additional_caches
                          for ch in channels):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._frame_condition.wait(remaining)
        return True

    # Channel power, interlock and charging

    @synchronized
    def set_operate_mode(self, mode):
        """
        Set the device operating mode.

        :param mode: ``OPERATE_MODE_NORMAL`` (0) or ``OPERATE_MODE_INTERLOCK`` (1).

        :returns: True if acknowledged, False otherwise.
        """
        self.ack_events[CMD_SET_OPERATE_MODE].clear()
        self._send_packet(CMD_SET_OPERATE_MODE, None, mode)
        if self._wait_for_ack_with_recovery(CMD_SET_OPERATE_MODE):
            return True
        logger.error("set_operate_mode No ACK!")
        return False

    @synchronized
    def get_operate_mode(self):
        """
        Query the current operating mode.

        :returns: 0 (normal), 1 (interlock), or None if no response.
        """
        ack_event = self.ack_events[CMD_GET_OPERATE_MODE]
        ack_event.clear()
        self._send_packet(CMD_GET_OPERATE_MODE, None, None)
        if ack_event.wait(self.com_timeout):
            return self.operate_mode
        self.operate_mode = None
        logger.warning("get_operate_mode No ACK!")
        return None

    @synchronized
    def set_channel_power(self, *channels, state):
        """
        Set the power state of one or more channels.

        :param channels: Channel numbers (1-based) to update.

        :param state: 1 to power on, 0 to power off.

        :returns: True if acknowledged, False otherwise.
        """
        if state not in (0, 1):
            raise ValueError("state must be 0 or 1")
        self._channel_mask(channels)  # Validate before any protection side effects.
        # A new explicit ON is the user's retry. Keep this handshake for older
        # alert firmware; the MCU still validates health and enforces protection.
        caps = getattr(self, '_device_capabilities', None) or {}
        alerts = caps.get('alerts', {})
        if state == 1 and isinstance(alerts, dict) and alerts.get('supported') is True:
            status = self.get_alert_status()
            if not status or not status['ready'] or status['io_fault']:
                return False
            selected = self._resolve_channels(channels)
            retry_mask = self._channel_mask(ch for ch in selected
                                            if status['channels'].get(ch, {}).get('trip'))
            if retry_mask and not self.reset_protection_trip(retry_mask):
                return False
        self.ack_events[CMD_SET_CHANNEL_POWER].clear()
        self._send_packet(CMD_SET_CHANNEL_POWER, channels, state)
        if self._wait_for_ack_with_recovery(CMD_SET_CHANNEL_POWER):
            return True
        logger.error("set_channel_power No ACK!")
        return False

    @synchronized
    def get_channel_power_status(self, *channels):
        """
        Query the power status of one or more channels.

        :param channels: Channels to query.

        :returns: For a single channel, its power state; for multiple, a dict {channel: state}; or None on timeout.
        """
        result = self._get_channel_status(CMD_GET_CHANNEL_POWER_MASK, channels)
        resolved = self._resolve_channels(channels)
        if result is not None and len(resolved) == 1:
            return result.get(resolved[0])
        return result

    @synchronized
    def set_channel_power_interlock(self, channel):
        """
        Select the only powered channel, or turn all channels off.

        This does not change the operating mode; use ``set_operate_mode()``
        to configure it.

        :param channel: Channel to power, or None to turn all channels off.

        :returns: True if acknowledged, False otherwise.
        """
        self.ack_events[CMD_SET_CHANNEL_POWER_INTERLOCK].clear()
        if channel is None:
            self._send_packet(CMD_SET_CHANNEL_POWER_INTERLOCK, None, 0)
        else:
            self._send_packet(CMD_SET_CHANNEL_POWER_INTERLOCK, [channel], 1)
        if self._wait_for_ack_with_recovery(CMD_SET_CHANNEL_POWER_INTERLOCK):
            return True
        logger.error("set_channel_power_interlock No ACK!")
        return False

    @synchronized
    def set_channel_keep_connection(self, *channels, enabled=True):
        """Select the fixed-current bypass, or restore main VBUS when disabled."""
        self._require_keep_connection()
        if enabled not in (True, False):
            raise ValueError("enabled must be True or False")
        selected = self._resolve_channels(channels)
        cmd = CMD_SET_CHANNEL_KEEP_CONNECTION if enabled else CMD_SET_CHANNEL_MAIN_POWER
        self.ack_events[cmd].clear()
        self._send_packet(cmd, selected, 1)
        return self._wait_for_ack_with_recovery(cmd)

    @synchronized
    def get_channel_charge_mode(self, *channels):
        """Return 0 (off), 1 (main), or 2 (keep connection), by selected channel."""
        self._require_keep_connection()
        selected = self._resolve_channels(channels)
        for ch in selected:
            self.channel_charge_modes.pop(ch, None)
        self._send_packet(CMD_GET_CHANNEL_CHARGE_MODE, selected, 0)
        if not self._wait_for_channel_cache(self.channel_charge_modes, selected):
            return None
        result = {ch: self.channel_charge_modes[ch] for ch in selected}
        if any(mode not in (0, 1, 2) for mode in result.values()):
            return None
        return result[selected[0]] if len(selected) == 1 else result

    @synchronized
    def get_channel_bc12_charging(self, *channels, timeout=None):
        """Read BC1.2 enablement. Return a bool for one port, a dict for several, or None on failure."""
        selected = self._resolve_channels(channels)
        if self._channel_mask(selected) > 0x0f:
            raise ValueError("BC1.2 channels must be in the range 1..4")
        mask = self._bc12_exchange(b'', timeout)
        if mask is None:
            return None
        states = {ch: bool(mask & (1 << (ch - 1))) for ch in selected}
        return states[selected[0]] if len(selected) == 1 else states

    def set_channel_bc12_charging(self, *channels, enabled, timeout=None):
        """Enable or disable BC1.2 on the selected ports. Return True on confirmation."""
        if not channels:
            raise ValueError("Select at least one BC1.2 channel")
        self._channel_mask(channels)
        return self.configure_bc12_charging(dict.fromkeys(channels, enabled), timeout=timeout)

    @synchronized
    def configure_bc12_charging(self, states, *, timeout=None):
        """Apply {1-based channel: bool} in one Hub reset. Changed settings re-enumerate USB devices.

        Return True when the response confirms all requested states, False on failure.
        timeout is the reply deadline in seconds. A timeout can follow a successful change.
        """
        if not isinstance(states, dict) or not states or any(type(on) is not bool for on in states.values()):
            raise ValueError("Expected a nonempty mapping of channels to booleans")
        ports = self._channel_mask(states)
        if ports > 0x0f:
            raise ValueError("BC1.2 channels must be in the range 1..4")
        enabled = self._channel_mask(ch for ch, on in states.items() if on)
        actual = self._bc12_exchange(bytes((ports, enabled)), timeout)
        return actual is not None and actual & ports == enabled

    def _require_keep_connection(self):
        if (self.product_type, self.hardware_version, self.revision) != (0x04, 2, 2):
            raise FeatureNotSupportedError("Keep connection requires HBP_USB3_4CH RevC")

    def _bc12_exchange(self, payload, timeout):
        if (self._control_fields() or {}).get('bc12') is not True:
            raise FeatureNotSupportedError("Device does not declare BC1.2 configuration")
        event = self.ack_events[CMD_BC12]
        event.clear()
        self._bc12_reply = None
        self._send_v3_packet(CMD_BC12, payload)
        if timeout is None:
            timeout = max(4.0 if payload else 1.0, self.com_timeout)
        if event.wait(timeout):
            return self._bc12_reply
        return None

    def _handle_bc12(self, channel, value):
        if isinstance(value, dict) and not value.get('stream'):
            data = value.get('payload', b'')
            if len(data) == 1 and data[0] <= 15:
                self._bc12_reply = data[0]

    def _handle_set_operate_mode(self, channel, value):
        """Log a set-operate-mode ACK; mode is refreshed by its query handler."""
        logger.debug("set_operate_mode ACK")

    def _handle_get_operate_mode(self, channel, value):
        """Cache the operating mode from a get-operate-mode reply."""
        self.operate_mode = value

    def _handle_set_channel_power_status(self, channel, value):
        """Validate a set-channel-power ACK without updating cached power state."""
        self.ack_events[CMD_SET_CHANNEL_POWER].response_ok = value in (0, 1)
        logger.debug("set_channel_power ACK: %s", value)

    def _handle_get_channel_power_status(self, channel, value):
        """Cache per-channel power state from a status reply."""
        if value not in (0, 1):
            return
        for ch in self._convert_channel(channel):
            self.channel_power_status[ch] = value
            logger.debug(f"power status: ch{ch} = {value}")

    def _handle_power_interlock_control(self, channel, value):
        """Validate a power-interlock ACK without updating cached power state."""
        self.ack_events[CMD_SET_CHANNEL_POWER_INTERLOCK].response_ok = value in (0, 1)
        logger.debug("power_interlock ACK: %s", value)

    # USB data lines, upstream host and link reporting

    @synchronized
    def set_channel_usb2_dataline(self, *channels, state):
        """
        Set the USB2.0 data-line state of one or more channels.

        :param channels: Channels to update.

        :param state: 1 to connect the data line, 0 to disconnect.

        :returns: True if acknowledged, False otherwise.
        """
        if not self._check_feature_support("usb2_data_switch"):
            self._raise_usb2_data_switch_unsupported()
        self.ack_events[CMD_SET_CHANNEL_DATALINE].clear()
        self._send_packet(CMD_SET_CHANNEL_DATALINE, channels, state)
        if self._wait_for_ack_with_recovery(CMD_SET_CHANNEL_DATALINE):
            return True
        logger.error("set_channel_usb2_dataline No ACK!")
        return False

    @synchronized
    def get_channel_usb2_dataline_status(self, *channels):
        """
        Query the USB2.0 data-line status of one or more channels.

        :param channels: Channels to query; if omitted, returns all known channels.

        :returns: Dict {channel: state} for the requested channels, or None on timeout.
        """
        if not self._check_feature_support("usb2_data_switch"):
            self._raise_usb2_data_switch_unsupported()
        return self._get_channel_status(CMD_GET_CHANNEL_USB2_DATALINE_MASK, channels)

    @synchronized
    def set_channel_usb3_dataline(self, *channels, state):
        """
        Set the USB3.0 data-line state of one or more channels.

        :param channels: Channels to update.

        :param state: 1 to connect the data line, 0 to disconnect.

        :returns: True if acknowledged, False otherwise.
        """
        if not self._check_feature_support("usb3_data_switch"):
            raise FeatureNotSupportedError("USB3 data switching is not supported by this product")
        channels = self._resolve_channels(channels)
        if state not in (0, 1):
            raise ValueError("state must be 0 or 1")
        self.ack_events[CMD_SET_CHANNEL_USB3_DATALINE].clear()
        self._send_packet(CMD_SET_CHANNEL_USB3_DATALINE, channels, state)
        if self._wait_for_ack_with_recovery(CMD_SET_CHANNEL_USB3_DATALINE):
            return True
        logger.error("set_channel_usb3_dataline No ACK!")
        return False

    @synchronized
    def get_channel_usb3_dataline_status(self, *channels):
        """
        Query the USB3.0 data-line status of one or more channels.

        :param channels: Channels to query; if omitted, returns all known channels.

        :returns: Dict {channel: state} for the requested channels, or None on timeout.
        """
        if not self._check_feature_support("usb3_data_switch"):
            raise FeatureNotSupportedError("USB3 data switching is not supported by this product")
        return self._get_channel_status(CMD_GET_CHANNEL_USB3_DATALINE_MASK, channels)

    def set_channel_dataline(self, *channels, state):
        """Deprecated USB2-only alias; use ``set_channel_usb2_dataline()``."""
        _warn_legacy_api('set_channel_dataline()', 'set_channel_usb2_dataline()')
        return self.set_channel_usb2_dataline(*channels, state=state)

    def get_channel_dataline_status(self, *channels):
        """Deprecated USB2-only alias; use ``get_channel_usb2_dataline_status()``."""
        _warn_legacy_api('get_channel_dataline_status()', 'get_channel_usb2_dataline_status()')
        return self.get_channel_usb2_dataline_status(*channels)

    @synchronized
    def set_upstream_host(self, host: int):
        """Select Host1 or Host2. Current firmware persists selection in Flash.

        Requires the declared upstream-host capability. Unsupported devices raise
        FeatureNotSupportedError. Returns False on rejection or timeout.
        :param int host: Upstream host number, 1 or 2.
        :returns: Whether matching confirmation arrived.
        :rtype: bool
        :raises ValueError: Invalid host number.
        :raises FeatureNotSupportedError: Switching is unsupported.
        """
        if isinstance(host, bool) or not isinstance(host, int) or host not in (1, 2):
            raise ValueError("host must be 1 or 2")
        self._require_upstream_host_switch()
        self._upstream_host = None
        event = self.ack_events[CMD_SET_UPSTREAM_HOST]
        event.clear()
        self._send_packet(CMD_SET_UPSTREAM_HOST, None, host)
        return event.wait(self.com_timeout) and self._upstream_host == host

    @synchronized
    def get_upstream_host(self):
        """Return 0/1/2, or None on device rejection/communication failure.

        Unsupported products/firmware raise FeatureNotSupportedError.
        :returns: Firmware host value 0, 1 or 2, or None.
        :rtype: int or None
        :raises FeatureNotSupportedError: Switching is unsupported.
        """
        self._require_upstream_host_switch()
        self._upstream_host = None
        event = self.ack_events[CMD_GET_UPSTREAM_HOST]
        event.clear()
        self._send_packet(CMD_GET_UPSTREAM_HOST, None, 0)
        return self._upstream_host if event.wait(self.com_timeout) else None

    @synchronized
    def report_port_links(self, token, masks=None):
        """Open a topology scan or publish its USB2 and SuperSpeed port masks."""
        payload = token.to_bytes(4, "little")
        if masks is not None:
            hs, ss = masks
            if not (0 <= hs <= 15 and 0 <= ss <= 15) or hs & ss:
                raise ValueError("Expected disjoint four-port masks")
            payload += bytes((hs, ss))
        event = self.ack_events[CMD_REPORT_PORT_LINK]
        event.clear()
        self._send_v3_packet(CMD_REPORT_PORT_LINK, payload)
        return event.wait(self.com_timeout) and self._last_v3_status.get(CMD_REPORT_PORT_LINK) == V3_STATUS_OK

    def _raise_usb2_data_switch_unsupported(self):
        """Raise a descriptive error when USB2 data-line control is absent."""
        product_info = PRODUCT_CATALOG.get(self.product_type)
        product_name = product_info["name"] if product_info else f"Unknown({self.product_type!r})"
        raise FeatureNotSupportedError(
            f"Device {product_name} does not declare USB2 data-line switching support.")

    def _require_upstream_host_switch(self):
        if not self._get_capabilities()["upstream_host_switch"].get("controllable"):
            raise FeatureNotSupportedError(
                "Device does not declare controllable upstream host selection")

    def _handle_set_channel_dataline(self, channel, value):
        """Cache per-channel USB2 data-line state from a set ACK."""
        for ch in self._convert_channel(channel):
            self.channel_dataline_status[ch] = value

    def _handle_get_channel_dataline(self, channel, value):
        """Cache per-channel USB2 data-line state from a status reply."""
        if value not in (0, 1):
            return
        for ch in self._convert_channel(channel):
            self.channel_dataline_status[ch] = value

    def _handle_usb3_dataline(self, channel, value):
        if value in (0, 1):
            for ch in self._convert_channel(channel):
                self.channel_usb3_dataline_status[ch] = value

    def _handle_upstream_host(self, channel, value):
        self._upstream_host = value if channel == 0 and value in (0, 1, 2) else None

    @synchronized
    def set_channel_name(self, channel, name):
        """
        Store a custom channel display name in the device.

        Empty names clear the custom name and make the device fall back to CHn.
        Names are stored as UTF-8, up to 15 bytes.

        :returns: True if acknowledged, False otherwise.
        """
        channel = int(channel)
        if channel < 1:
            raise ValueError("channel must be >= 1")
        ack_event = self.ack_events[CMD_SET_CHANNEL_NAME]
        ack_event.clear()
        payload = bytes([channel]) + self._encode_channel_name(name)
        self._send_v3_packet(CMD_SET_CHANNEL_NAME, payload)
        if ack_event.wait(max(0.2, self.com_timeout)):
            return True
        logger.error("set_channel_name No ACK!")
        return False

    @synchronized
    def get_channel_name(self, channel):
        """
        Query a channel display name from the device.

        :returns: Stored name, or default CHn if unset or no response is received.
        """
        channel = int(channel)
        if channel < 1:
            raise ValueError("channel must be >= 1")
        ack_event = self.ack_events[CMD_GET_CHANNEL_NAME]
        ack_event.clear()
        self.channel_names.pop(channel, None)
        self._send_v3_packet(CMD_GET_CHANNEL_NAME, [channel])
        if ack_event.wait(max(0.2, self.com_timeout)):
            return self.channel_names.get(channel, self._default_channel_name(channel))
        logger.debug("get_channel_name No ACK (may be old firmware)")
        return self._default_channel_name(channel)

    def get_channel_names(self, *channels):
        """Query display names for one or more channels."""
        resolved = self._resolve_channels(channels)
        return {ch: self.get_channel_name(ch) for ch in resolved}

    @staticmethod
    def _default_channel_name(channel):
        return f"CH{int(channel)}"

    def _handle_channel_name(self, channel, value):
        """Cache a channel display name from a V3 response."""
        if not (isinstance(value, dict) and value.get("v3")):
            logger.debug("channel_name ACK without V3 payload")
            return
        payload = bytes(value.get("payload", b""))
        if len(payload) < 1:
            return
        ch = int(payload[0])
        if ch < 1:
            return
        try:
            name = payload[1:].decode("utf-8", errors="ignore").strip("\x00 \r\n\t")
        except Exception:
            name = ""
        self.channel_names[ch] = name or f"CH{ch}"
