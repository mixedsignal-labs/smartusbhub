# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Overcurrent protection, alert thresholds, latches and event subscriptions."""

from . import logger
from ._command_lock import synchronized
from ._product_catalog import PRODUCT_CATALOG
from ._device_protocol import (
    ALERT_TYPES, CMD_ALERT_CONFIG, CMD_ALERT_EVENT, CMD_ALERT_EVENT_SUBSCRIPTION,
    CMD_CLEAR_ALERT_LATCH, CMD_CLEAR_CHANNEL_OC_LATCH, CMD_GET_ALERT_STATUS,
    CMD_GET_CHANNEL_OC_STATUS, CMD_RESET_PROTECTION_TRIP,
)
from .errors import FeatureNotSupportedError


class _ProtectionAndAlerts:
    """Overcurrent protection, alert thresholds, latches and event subscriptions."""

    # Protection and alerts

    @synchronized
    def get_channel_oc_status(self):
        """
        Query per-channel overcurrent status.

        :returns: Dict {channel: {'active': bool, 'latch': bool}}, or None on timeout. 'active' is the OC pin/comparator state; 'latch' is OC history until cleared.

        :raises FeatureNotSupportedError: If overcurrent reporting is unavailable.
        """
        if not self._check_feature_support("overcurrent"):
            self._raise_overcurrent_unsupported()
        if self._get_capabilities()["overcurrent"].get("status_api") == "alerts":
            status = self.get_alert_status()
            if status is None:
                return None
            return {ch: {"active": bool(item["active"] & 1),
                         "latch": bool(item["history"] & 1)}
                    for ch, item in status["channels"].items()}
        ack_event = self.ack_events[CMD_GET_CHANNEL_OC_STATUS]
        ack_event.clear()
        self._send_packet(CMD_GET_CHANNEL_OC_STATUS, None, 0)
        if ack_event.wait(self.com_timeout):
            return {ch: {'active': self.channel_oc_active.get(ch, False),
                         'latch': self.channel_oc_latch.get(ch, False)}
                    for ch in sorted(self.channel_oc_active)}
        logger.error("get_channel_oc_status No ACK!")
        return None

    @synchronized
    def clear_channel_oc_latch(self, *channels):
        """
        Clear the sticky overcurrent latch for one or more channels.

        Devices with ``overcurrent.status_api == "alerts"`` use
        ``clear_alert_latch()`` for history and ``reset_protection_trip()``
        to unlock protection instead.

        :param channels: Channels to clear; no arguments clears all channels.

        :returns: True if acknowledged, False otherwise.

        :raises FeatureNotSupportedError: If overcurrent status is unsupported
            or the device uses the alerts interface.
        """
        if not self._check_feature_support("overcurrent"):
            self._raise_overcurrent_unsupported()
        if self._get_capabilities()["overcurrent"].get("status_api") == "alerts":
            raise FeatureNotSupportedError(
                "measurement hardware protection separates history from power locks; use "
                "clear_alert_latch() for history or reset_protection_trip() to unlock.")
        if not channels:
            n = self.max_channels if isinstance(self.max_channels, int) and 0 < self.max_channels <= 16 else 7
            channels = tuple(range(1, n + 1))
        ack_event = self.ack_events[CMD_CLEAR_CHANNEL_OC_LATCH]
        ack_event.clear()
        self._send_packet(CMD_CLEAR_CHANNEL_OC_LATCH, channels, 0)
        if ack_event.wait(self.com_timeout):
            return True
        logger.error("clear_channel_oc_latch No ACK!")
        return False

    @synchronized
    def get_alert_config(self, channel, kind):
        """Read the applied comparator rule. Threshold units: mA, mV or mW."""
        if type(channel) is not int or not 1 <= channel <= self.max_channels:
            raise ValueError("Invalid channel")
        return self._decode_alert_config(self._alert_exchange(CMD_ALERT_CONFIG, bytes([channel, self._alert_type(kind)])))

    @synchronized
    def get_alert_defaults(self, channel, kind):
        """Read MCU factory defaults without changing the active rule."""
        if type(channel) is not int or not 1 <= channel <= self.max_channels:
            raise ValueError("Invalid channel")
        return self._decode_alert_config(self._alert_exchange(
            CMD_ALERT_CONFIG, bytes([channel, self._alert_type(kind), 0])))

    @synchronized
    def set_alert_config(self, channel, kind, threshold, enabled=True, samples=1, action="notify"):
        """Set one rule; return applied rule or None on failure.

        USB3 FW1.0.0 persists settings to App Flash before success. Identical settings do not erase Flash.

        power_off_lock disconnects power/data and blocks all power-on paths.
        UC/UV are ignored while off and for100ms after switching on. Comparator
        thresholds are quantized; raw_threshold is the verified register value.
        """
        t = self._alert_type(kind)
        if type(channel) is not int or not 1 <= channel <= self.max_channels:
            raise ValueError("Invalid channel")
        if type(threshold) is not int or not 0 <= threshold < (5000, 5000, 9000, 9000, 45000)[t]:
            raise ValueError("Threshold outside comparator range")
        if type(enabled) is not bool or type(samples) is not int or samples not in (1, 4, 8, 16):
            raise ValueError("enabled must be bool; samples must be1,4,8 or16")
        if action not in ("notify", "power_off_lock"):
            raise ValueError("Invalid alert action")
        payload = bytes([channel, t, enabled, samples, action == "power_off_lock", 0]) + threshold.to_bytes(4, "little")
        # Capture holds the measurement hardware bus at a higher RTOS priority. Configuration
        # needs an uninterrupted threshold/readback/REFRESH session.
        streaming = self._capture_stream_enabled
        if streaming and not self._capture_stream(False):
            raise RuntimeError("无法暂停采集，告警配置未发送")
        try:
            return self._decode_alert_config(self._alert_exchange(CMD_ALERT_CONFIG, payload))
        finally:
            if streaming and not self._capture_stream(True):
                raise RuntimeError("告警配置已处理，但采集恢复失败，请检查采集状态")

    @synchronized
    def get_alert_status(self):
        """Query MCU-cached status without consuming chip read-to-clear registers."""
        p = self._alert_exchange(CMD_GET_ALERT_STATUS)
        if p is None or len(p) != 32 or p[0] != 1:
            return None
        return dict(ready=bool(p[1]), io_fault=bool(p[2]), subscribed=bool(p[3]),
                    sequence=int.from_bytes(p[4:8], "little"), tick_ms=int.from_bytes(p[8:12], "little"),
                    dropped_events=int.from_bytes(p[12:16], "little"),
                    channels={ch+1: dict(active=p[16+4*ch], history=p[17+4*ch],
                              trip=p[18+4*ch], power=bool(p[19+4*ch])) for ch in range(4)})

    @synchronized
    def clear_alert_latch(self, channel_mask):
        """Clear alert history.

        :param int channel_mask: Channel bitmask; bit 0 selects CH1.
        :returns: Whether the device confirmed the mask.
        :rtype: bool
        :raises FeatureNotSupportedError: Alerts are unsupported.
        :raises ValueError: Invalid channel mask."""
        p = self._alert_mask(channel_mask)
        return self._alert_exchange(CMD_CLEAR_ALERT_LATCH, p) == p

    @synchronized
    def reset_protection_trip(self, channel_mask):
        """Unlock off ports only after a fresh healthy monitor read; never powers on.

        A cleared comparator with power off cannot prove a load fault was removed.
        A subsequent power-on is an explicit retry, and may trip again.
        """
        p = self._alert_mask(channel_mask)
        return self._alert_exchange(CMD_RESET_PROTECTION_TRIP, p) == p

    @synchronized
    def subscribe_alert_events(self, enabled=True):
        """Register CMD_ALERT_EVENT callback first; callback runs on receive thread."""
        if type(enabled) is not bool:
            raise ValueError("enabled must be bool")
        p = bytes([enabled])
        return self._alert_exchange(CMD_ALERT_EVENT_SUBSCRIPTION, p) == p

    def _raise_overcurrent_unsupported(self):
        """Raise FeatureNotSupportedError when overcurrent status is unsupported."""
        product_info = PRODUCT_CATALOG.get(self.product_type)
        product_name = product_info["name"] if product_info else f"Unknown({self.product_type!r})"
        raise FeatureNotSupportedError(
            f"Device {product_name} does not declare overcurrent status reporting support.")

    def _handle_oc_status(self, channel, value):
        """
        Update per-channel overcurrent state from an OC status frame.

        :param channel: Active-OC bitmask (FLAG# currently asserted).

        :param value: Latched-OC bitmask (sticky until cleared).
        """
        active_mask, latch_mask = channel, value
        logger.debug(f"OC status: active=0x{active_mask:02X} latch=0x{latch_mask:02X}")
        n = self.max_channels if isinstance(self.max_channels, int) and 0 < self.max_channels <= 16 else 7
        for ch in range(1, n + 1):
            idx = ch - 1
            self.channel_oc_active[ch] = bool(active_mask & (1 << idx))
            self.channel_oc_latch[ch] = bool(latch_mask & (1 << idx))

    def _handle_alert_response(self, channel, value):
        if isinstance(value, dict) and value.get("v3") and not value.get("stream"):
            # _dispatch_frame already verifies command + request ID + status.
            self._alert_replies[value["_alert_cmd"]] = bytes(value["payload"])

    def _handle_alert_event(self, channel, value):
        if not isinstance(value, dict) or not value.get("stream"):
            return
        p = value.get("payload", b"")
        if len(p) != 12 or not 1 <= p[8] <= self.max_channels or p[10] > 1 or p[11] > 1:
            return
        event = dict(sequence=int.from_bytes(p[:4], "little"),
                     tick_ms=int.from_bytes(p[4:8], "little"), channel=p[8],
                     causes=p[9], action="power_off_lock" if p[10] else "notify", power=bool(p[11]))
        self.last_alert_event = event
        self._invoke_callback(CMD_ALERT_EVENT, p[8], dict(event))

    def _alert_exchange(self, cmd, payload=b""):
        if self._get_capabilities().get("alerts", {}).get("supported") is not True:
            raise FeatureNotSupportedError("Device does not declare measurement hardware alert support")
        event = self.ack_events[cmd]
        event.clear()
        self._alert_replies.pop(cmd, None)
        self._send_v3_packet(cmd, payload)
        if not event.wait(max(0.5, self.com_timeout)):
            return None
        return self._alert_replies.pop(cmd, None)

    @staticmethod
    def _alert_type(kind):
        try:
            return ALERT_TYPES.index(kind)
        except ValueError:
            raise ValueError("kind must be one of " + ", ".join(ALERT_TYPES)) from None

    @staticmethod
    def _decode_alert_config(p):
        if p is None or len(p) != 14 or p[1] >= len(ALERT_TYPES):
            return None
        return dict(channel=p[0], kind=ALERT_TYPES[p[1]], enabled=bool(p[2]),
                    samples=p[3], action="power_off_lock" if p[4] else "notify",
                    threshold=int.from_bytes(p[6:10], "little"),
                    raw_threshold=int.from_bytes(p[10:14], "little"))

    def _alert_mask(self, channel_mask):
        if type(channel_mask) is not int or not 1 <= channel_mask < (1 << self.max_channels):
            raise ValueError("Invalid channel mask")
        return bytes([channel_mask])
