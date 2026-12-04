# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Port voltage, current, power, sampling settings and measurement streams."""

import time

from . import _capability_decoder as _capabilities
from . import logger
from ._command_lock import synchronized
from ._product_catalog import PRODUCT_CATALOG
from ._device_protocol import (
    CMD_GET_CHANNEL_CURRENT, CMD_GET_CHANNEL_MEASUREMENTS, CMD_GET_CHANNEL_VOLTAGE,
    CMD_LAB_CAPTURE, CMD_MEASUREMENT_FILTER, CMD_MEASUREMENT_RATE, V3_HEADER_LEN,
    V3_LEGACY_HEADER_LEN, V3_MEAS_FLAG_STREAM_DISABLE, V3_MEAS_FLAG_STREAM_ENABLE,
    V3_STATUS_OK,
)
from .errors import FeatureNotSupportedError, _warn_legacy_api


def decode_measurement_capture_batch(payload):
    """Decode 0x28 measurement STREAM batches (not the one-byte command ACK).

    Timestamps bound the host-requested measurement hardware snapshot: ``refresh_us`` is the
    request time and ``read_us`` the completed read, NOT the ADC conversion
    instant or USB send time. Values use mV/mA. All counters wrap at 2**32.
    Conversion count identifies measurement hardware progress independently of MCU sequence.
    """
    import struct
    payload = bytes(payload)
    if len(payload) < 16:
        raise ValueError("Truncated capture header")
    version, count, record_size, mask, drops, errors, duplicates = struct.unpack_from(
        '<4B3I', payload)
    if (version not in (1, 2, 3) or not 0 <= count <= 7 or record_size != 48
            or (mask & 15) != 15 or (mask >> 4) not in range(len(_capabilities._MEASUREMENT_FILTER_NAMES))
            or (version == 1 and mask != 15)):
        raise ValueError("Unsupported capture format")
    header = 20 if version >= 3 else 16
    if len(payload) != header + count * record_size:
        raise ValueError("Invalid capture length")
    rate = struct.unpack_from('<H', payload, 16)[0] if version >= 3 else 500
    if not 0 < rate <= 65535:
        raise ValueError('Invalid sample rate')
    records = []
    for offset in range(header, len(payload), record_size):
        values = struct.unpack_from('<4I8H', payload, offset)
        records.append(dict(sequence=values[0], refresh_us=values[1],
                            read_us=values[2], conversion_count=values[3],
                            voltage_mv=list(values[4:8]), current_ma=list(values[8:12])))
        records[-1]['power_uw'] = list(struct.unpack_from('<4I', payload, offset + 32))
    return dict(drops=drops, errors=errors, duplicates=duplicates, records=records,
                filter=mask >> 4, sample_rate=rate)


# Public spelling used by SDK 1.3.x. Both names bind to the same decoder.
decode_usb3_capture_batch = decode_measurement_capture_batch


class _PortMeasurements:
    """Port voltage, current, power, sampling settings and measurement streams."""

    # Measurements, streaming and sampling settings

    @synchronized
    def get_channel_voltage(self, channel):
        """
        Read the voltage of a single channel.

        :param channel: Channel to query.

        :returns: Voltage in mV, or None on timeout.

        :raises FeatureNotSupportedError: If the model lacks ADC monitoring.

        :raises ValueError: If a list/tuple is passed instead of a single channel.
        """
        if isinstance(channel, (list, tuple)):
            raise ValueError("get_channel_voltage only supports a single channel")
        if not self._check_feature_support("adc"):
            self._raise_adc_unsupported()

        ack_event = self.ack_events[CMD_GET_CHANNEL_VOLTAGE]
        ack_event.clear()
        self._send_packet(CMD_GET_CHANNEL_VOLTAGE, [channel])
        if ack_event.wait(self.com_timeout):
            return self.channel_voltages.get(channel)
        logger.error("get_channel_voltage No ACK!")
        return None

    @synchronized
    def get_channel_current(self, channel):
        """
        Read the current of a single channel.

        :param channel: Channel to query.

        :returns: Current in mA, or None on timeout.

        :raises FeatureNotSupportedError: If the model lacks ADC monitoring.

        :raises ValueError: If a list/tuple is passed instead of a single channel.
        """
        if isinstance(channel, (list, tuple)):
            raise ValueError("get_channel_current only supports a single channel")
        if not self._check_feature_support("adc"):
            self._raise_adc_unsupported()

        ack_event = self.ack_events[CMD_GET_CHANNEL_CURRENT]
        ack_event.clear()
        self._send_packet(CMD_GET_CHANNEL_CURRENT, [channel])
        if ack_event.wait(self.com_timeout):
            return self.channel_currents.get(channel)
        logger.error("get_channel_current No ACK!")
        return None

    def get_channel_power(self, channel):
        """Query one channel's power in mW, or None if unavailable.

        Uses hardware power from the measurement frame when supplied. Legacy
        devices fall back to V*I/1000 using their sequential voltage/current
        queries; that estimate is not a simultaneous hardware power sample.
        """
        if isinstance(channel, (list, tuple)):
            raise ValueError("get_channel_power only supports a single channel")
        values = self.get_channel_measurements(channel)
        item = values.get(channel) if values else None
        if not item or not item.get("valid") or not item.get("fresh"):
            return None
        if item.get("power") is not None:
            return item["power"]
        v, i = item.get("voltage"), item.get("current")
        return v * i / 1000.0 if v is not None and i is not None else None

    @synchronized
    def get_channel_measurements(self, *channels):
        """
        Send a request and wait for voltage/current/power readings.

        This queries the device; unlike get_cached_measurements(), it does not
        simply return a cached value. It does not start streaming.

        :param channels: Channels to query; if omitted, all channels are queried.

        :returns: Dict {channel: {"voltage", "current", "power", "fresh", "stale", "valid"}}.
            Units are mV, mA and mW. ``power`` comes from the device when supplied,
            is estimated from sequential voltage/current queries on legacy firmware,
            or is None when unavailable. Returns None if no valid reply is obtained.

        :raises FeatureNotSupportedError: If the model lacks ADC monitoring.
        """
        if not self._check_feature_support("adc"):
            self._raise_adc_unsupported()
        channels = self._resolve_channels(channels)

        if self._is_legacy_v1_firmware() or self._uses_legacy_measurement_queries():
            result = {}
            for ch in channels:
                voltage_event = self.ack_events[CMD_GET_CHANNEL_VOLTAGE]
                voltage_event.clear()
                self._send_packet(CMD_GET_CHANNEL_VOLTAGE, [ch])
                if not voltage_event.wait(self.com_timeout):
                    logger.error("get_channel_measurements legacy voltage No ACK!")
                    return None

                current_event = self.ack_events[CMD_GET_CHANNEL_CURRENT]
                current_event.clear()
                self._send_packet(CMD_GET_CHANNEL_CURRENT, [ch])
                if not current_event.wait(self.com_timeout):
                    logger.error("get_channel_measurements legacy current No ACK!")
                    return None

                result[ch] = {
                    "voltage": self.channel_voltages.get(ch),
                    "current": self.channel_currents.get(ch),
                    "power": (self.channel_voltages.get(ch) * self.channel_currents.get(ch) / 1000.0
                              if self.channel_voltages.get(ch) is not None and self.channel_currents.get(ch) is not None else None),
                    "fresh": True,
                    "stale": False,
                    "valid": True,
                }
            return result

        ack_event = self.ack_events[CMD_GET_CHANNEL_MEASUREMENTS]
        channel_mask = self._channel_mask(channels)
        for attempt in range(3):
            ack_event.clear()
            self._send_v3_packet(CMD_GET_CHANNEL_MEASUREMENTS, [channel_mask, 0x00])
            if ack_event.wait(self.com_timeout):
                if self._last_v3_status.get(CMD_GET_CHANNEL_MEASUREMENTS) == V3_STATUS_OK:
                    result = self._measurement_snapshot(channels, valid_default=True)
                    has_fresh = any(item["fresh"] for item in result.values())
                    if result and any(item["valid"] for item in result.values()) and has_fresh:
                        return result
                    if attempt < 2:
                        time.sleep(0.06)
                        continue
                    logger.warning("V3 measurement response contained no valid channel data")
                else:
                    logger.warning("V3 measurement command returned an error")
                break
            if attempt < 2:
                time.sleep(0.02)

        logger.error("get_channel_measurements No ACK!")
        return None

    def get_stream_channel_measurements(self, *channels, timeout=None, wait_new_sample=True):
        """
        Read the next measurements from an enabled V3 stream.

        Does not send a request; the device must already have streaming enabled via
        :meth:`set_channel_measurement_stream`.

        Batch capture consumes unread samples in order, waiting only when its
        queue is empty. Other streams wait for a new sample tick or frame.

        :param channels: Channels to include; if omitted, all channels.

        :param timeout: Wait timeout in seconds; defaults to ``self.com_timeout``.

        :param wait_new_sample: For non-capture streams, True waits for a new
            sample tick; False accepts the next frame even with the same tick.
            Batch capture always consumes its unread queue regardless of this flag.

        :returns: Dict of per-channel readings (with sample_tick/sample_period_ms), or None.
        """
        if not self._check_feature_support("adc"):
            self._raise_adc_unsupported()
        channels = self._resolve_channels(channels)
        if timeout is None:
            timeout = self.com_timeout

        deadline = time.monotonic() + timeout
        with self._measurement_stream_condition:
            start_seq = self._measurement_stream_seq
            start_tick = self._measurement_stream_tick
            while True:
                if self._capture_stream_enabled and self._capture_queue:
                    sample = self._capture_queue.popleft()
                    return {ch: sample[ch] for ch in channels if ch in sample}
                has_channels = any(ch in self.channel_voltages or ch in self.channel_currents
                                   for ch in channels)
                got_new_frame = self._measurement_stream_seq != start_seq
                got_new_sample = (self._measurement_stream_tick is not None
                                  and (start_tick is None
                                       or self._measurement_stream_tick != start_tick))
                if has_channels and (got_new_sample if wait_new_sample else got_new_frame):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._measurement_stream_condition.wait(remaining)

            return self._measurement_snapshot(channels, valid_default=False, include_stream_meta=True)

    @synchronized
    def set_channel_measurement_stream(self, *channels, enabled=True, wait_ack=True):
        """
        Enable or disable V3 measurement streaming.

        Stream frames are unsolicited V3 notifications and are not acknowledged by
        the host.

        :param channels: Channels to stream; if omitted, all channels.

        :param enabled: True to enable streaming, False to disable.

        :param wait_ack: If True, wait for the command ACK before returning.

        :returns: True on success (or when ``wait_ack`` is False), False on rejection or timeout.
        """
        if not self._check_feature_support("adc"):
            self._raise_adc_unsupported()
        channels = self._resolve_channels(channels)
        if self._uses_legacy_measurement_queries():
            if enabled:
                raise FeatureNotSupportedError("旧固件支持逐通道测量，不支持V3测量流。" + self.get_protocol_info()["message"])
            return True
        if self.supports_measurement_capture():
            return self._capture_stream(enabled, wait_ack)
        channel_mask = self._channel_mask(channels)
        flags = V3_MEAS_FLAG_STREAM_ENABLE if enabled else V3_MEAS_FLAG_STREAM_DISABLE
        ack_event = self.ack_events[CMD_GET_CHANNEL_MEASUREMENTS]
        ack_event.clear()
        self._send_v3_packet(CMD_GET_CHANNEL_MEASUREMENTS, [channel_mask, flags])
        if not wait_ack:
            self._track_async_v3_request(CMD_GET_CHANNEL_MEASUREMENTS)
            return True
        if ack_event.wait(self.com_timeout):
            return True
        logger.error("set_channel_measurement_stream No ACK!")
        return False

    def get_cached_measurements(self, *channels):
        """
        Return cached measurements without sending a command or waiting.

        This is not equivalent to a fresh voltage/current query. Cached data
        may predate this call; fresh/valid describe the last received frame,
        not an elapsed-time guarantee.

        Returns the latest cache populated by a measurement query or stream.
        Starting a stream is not required.

        :param channels: Channels to include; if omitted, all channels.

        :returns: Dict of per-channel readings, or None if nothing has been received.
        """
        if not self._check_feature_support("adc"):
            self._raise_adc_unsupported()
        return self._cached_measurements(channels)

    def get_latest_measurements(self, *channels):
        """Deprecated cache-only alias; use get_cached_measurements()."""
        _warn_legacy_api('get_latest_measurements()', 'get_cached_measurements()')
        # Published 1.2.1 also permits an empty cache on devices without ADC.
        return self._cached_measurements(channels)

    def supports_measurement_capture(self):
        """Whether the device declares batch capture, independent of its rate."""
        group = self._get_capabilities()["measurement"]
        return (group.get("supported") is True and group.get("capture") is True
                and bool(self.supported_sample_rates()))

    def supported_measurement_filters(self):
        """Return mode IDs explicitly advertised by the device; legacy 0/1 retain meaning."""
        names = _capabilities._MEASUREMENT_FILTER_NAMES
        declared = self._get_capabilities()["measurement"].get("filters", [])
        return tuple(i for i, name in enumerate(names) if name in declared)

    def measurement_filter_options(self):
        """Return the supported filter options with id, display name, hardware_points and software_points."""
        names = ('瞬时', '硬件平均（8点）', '轻度平滑（8＋16点）',
                 '均衡（8＋32点）', '稳定优先（8＋64点）')
        supported = self.supported_measurement_filters()
        return [dict(id=row['id'], name=names[row['id']] if row['id'] < len(names) else row['name'],
                     hardware_points=row['hardware_samples'], software_points=row['software_samples'])
                for row in _capabilities._CAP_ENUMS['filter_modes'] if row['id'] in supported]

    @synchronized
    def get_measurement_filter(self):
        """Read the measurement filter mode.

        :returns: 0 for instantaneous, 1 for avg8, 2/3/4 for avg8+SW16/32/64, or None on failure.
        :rtype: int or None
        :raises FeatureNotSupportedError: Filters are not declared.
        """
        if not self._get_capabilities()["measurement"].get("filters"):
            raise FeatureNotSupportedError('Device does not declare configurable measurement filters')
        event = self.ack_events[CMD_MEASUREMENT_FILTER]
        event.clear()
        self._filter_reply = None
        self._send_v3_packet(CMD_MEASUREMENT_FILTER)
        return self.measurement_filter if event.wait(self.com_timeout) and self._filter_reply in self.supported_measurement_filters() else None

    @synchronized
    def set_measurement_filter(self, mode):
        """Select a device-declared filter: 0 instant, 1 PAC avg8,
        2/3/4 PAC avg8 plus firmware SW16/32/64. Saved by current product firmware to device Flash; reboot restores
        the selected mode (factory reset: 3). Stop/restart capture and verify by query after setting.
        """
        if type(mode) is not int or mode not in range(len(_capabilities._MEASUREMENT_FILTER_NAMES)):
            raise ValueError('unknown measurement filter ID')
        if mode not in self.supported_measurement_filters():
            raise FeatureNotSupportedError('Requested measurement filter is not declared by this device')
        streaming = self._capture_stream_enabled
        if streaming and not self._capture_stream(False):
            return False
        event = self.ack_events[CMD_MEASUREMENT_FILTER]
        event.clear()
        self._filter_reply = None
        self._send_v3_packet(CMD_MEASUREMENT_FILTER, [mode])
        success = event.wait(self.com_timeout) and self._filter_reply == mode
        if success:
            event.clear()
            self._filter_reply = None
            self._send_v3_packet(CMD_MEASUREMENT_FILTER)
            success = event.wait(self.com_timeout) and self._filter_reply == mode
        if streaming:
            success = self._capture_stream(True) and success
        return bool(success)

    def supported_sample_rates(self):
        """Return declared measurement sample rates in samples per second.

        :returns: Declared rates, or an empty tuple.
        :rtype: tuple
        """
        rates = self._get_capabilities()["measurement"].get("sample_rates", [])
        if isinstance(rates, list) and all(type(n) is int and 0 < n <= 65535 for n in rates):
            return tuple(rates)
        return ()

    @synchronized
    def get_measurement_sample_rate(self):
        """Read the measurement sample rate.

        A device declaring only 500 samples/s returns 500 without a query.

        :returns: Rate in samples/s, or None on failed query.
        :rtype: int or None
        :raises FeatureNotSupportedError: No declared rates.
        """
        rates = self.supported_sample_rates()
        if not rates:
            raise FeatureNotSupportedError('Selectable sample rates require USB3 RevB')
        if rates == (500,):
            self.measurement_sample_rate = 500
            return 500
        event = self.ack_events[CMD_MEASUREMENT_RATE]
        event.clear(); self._sample_rate_reply = None
        self._send_v3_packet(CMD_MEASUREMENT_RATE)
        return self.measurement_sample_rate if event.wait(self.com_timeout) and self._sample_rate_reply in rates else None

    @synchronized
    def set_measurement_sample_rate(self, rate):
        """Select a declared measurement sample rate.

        Active capture is paused and resumed around the change.

        :param int rate: Rate in samples/s.
        :returns: Whether the change and capture recovery succeeded.
        :rtype: bool
        :raises ValueError: Rate is not a positive uint16.
        :raises FeatureNotSupportedError: Rate is not declared.
        """
        if type(rate) is not int or not 0 < rate <= 65535:
            raise ValueError("sample rate must be a positive uint16 declared by the device")
        rates = self.supported_sample_rates()
        if rate not in rates:
            raise FeatureNotSupportedError('Requested sample rate is not declared by this device')
        if rates == (500,):
            self.measurement_sample_rate = 500
            return True
        streaming = self._capture_stream_enabled
        if streaming and not self._capture_stream(False):
            return False
        event = self.ack_events[CMD_MEASUREMENT_RATE]
        event.clear(); self._sample_rate_reply = None
        self._send_v3_packet(CMD_MEASUREMENT_RATE, [rate & 255, rate >> 8])
        success = event.wait(self.com_timeout) and self._sample_rate_reply == rate
        if streaming:
            success = self._capture_stream(True) and success
        return bool(success)

    def _raise_adc_unsupported(self):
        """Raise FeatureNotSupportedError when voltage/current monitoring is absent."""
        product_info = PRODUCT_CATALOG.get(self.product_type)
        product_name = product_info["name"] if product_info else f"Unknown({self.product_type!r})"
        raise FeatureNotSupportedError(
            f"Device {product_name} does not declare voltage/current monitoring support.")

    def _uses_legacy_measurement_queries(self):
        """Shipped USB2 four-port firmware uses V1 voltage/current queries."""
        return (getattr(self, "product_type", None) == 0x00
                and self.capabilities_source == "legacy")

    def _cached_measurements(self, channels):
        channels = self._resolve_channels(channels)
        with self._measurement_stream_condition:
            result = self._measurement_snapshot(channels, valid_default=False, include_stream_meta=True)
        return result if result else None

    def _measurement_snapshot(self, channels, valid_default, include_stream_meta=False):
        """
        Snapshot cached measurements for the given channels.

        :param channels: Channels to include.

        :param valid_default: Default for the "valid" flag when not yet known.

        :param include_stream_meta: Include sample_tick/sample_period_ms entries.

        :returns: Dict {channel: {voltage, current, power, fresh, stale, valid, ...}}.
        """
        result = {}
        for ch in channels:
            if ch not in self.channel_voltages and ch not in self.channel_currents:
                continue
            fresh = self.channel_measurement_fresh.get(ch, False)
            entry = {
                "voltage": self.channel_voltages.get(ch),
                "current": self.channel_currents.get(ch),
                "power": self.channel_powers.get(ch),
                "fresh": fresh,
                "stale": not fresh,
                "valid": self.channel_measurement_valid.get(ch, valid_default),
            }
            if include_stream_meta:
                entry["sample_tick"] = self.channel_measurement_sample_tick.get(ch)
                entry["sample_period_ms"] = self._measurement_stream_period_ms
            result[ch] = entry
        return result

    def _handle_get_channel_voltage(self, channel, value):
        """Cache per-channel voltage (mV) from a V2 voltage reply."""
        if isinstance(value, list) and len(value) == 2:
            mv = (value[0] << 8) | value[1]
            for ch in self._convert_channel(channel):
                self.channel_voltages[ch] = mv
                logger.debug(f"voltage: ch{ch} = {mv} mV")
        else:
            logger.error("Invalid voltage value received")

    def _handle_get_channel_current(self, channel, value):
        """Cache per-channel current (mA) from a V2 current reply."""
        if isinstance(value, list) and len(value) == 2:
            ma = (value[0] << 8) | value[1]
            for ch in self._convert_channel(channel):
                self.channel_currents[ch] = ma
                logger.debug(f"current: ch{ch} = {ma} mA")
        else:
            logger.error("Invalid current value received")

    def _handle_get_channel_measurements(self, channel, value):
        """Route a measurement frame to the V3 or legacy decoder."""
        if isinstance(value, dict) and value.get("v3"):
            payload = value.get("payload", b"")
            event = getattr(self, "ack_events", {}).get(CMD_GET_CHANNEL_MEASUREMENTS)
            control_ack = getattr(event, "measurement_control_ack", None)
            decoded = (not value.get("stream") and control_ack is not None
                       and payload in (b"", control_ack))
            decoded = decoded or self._handle_v3_measurements(
                payload,
                update_stream=(not getattr(self, '_capture_stream_enabled', False)
                               or bool(value.get('stream'))))
            if not value.get("stream"):
                if event is not None:
                    event.response_ok = decoded
        else:
            self._handle_legacy_measurements(value)

    def _handle_legacy_measurements(self, value):
        """
        Decode a legacy (V2-style) batch measurement payload.

        :param value: Raw payload bytes: channel_mask [fresh_mask] then 4 bytes per channel.
        """
        if not isinstance(value, (bytes, bytearray)) or len(value) < 1:
            logger.error("Invalid measurement payload received")
            return

        channel_mask = value[0]
        channels = self._convert_channel(channel_mask)
        old_len = 1 + 4 * len(channels)
        new_len = 2 + 4 * len(channels)
        if len(value) >= new_len:
            fresh_mask, pos = value[1], 2
        elif len(value) >= old_len:
            fresh_mask, pos = channel_mask, 1
        else:
            logger.error("Truncated measurement payload received")
            return

        for ch in channels:
            if pos + 4 > len(value):
                logger.error("Truncated measurement payload received")
                break
            self.channel_voltages[ch] = (value[pos] << 8) | value[pos + 1]
            self.channel_currents[ch] = (value[pos + 2] << 8) | value[pos + 3]
            self.channel_measurement_fresh[ch] = bool(fresh_mask & (1 << (ch - 1)))
            logger.debug(f"measurement: ch{ch} = {self.channel_voltages[ch]} mV, "
                         f"{self.channel_currents[ch]} mA")
            pos += 4

    def _handle_v3_measurements(self, value, update_stream=True):
        """
        Decode a V3 batch/stream measurement payload and notify stream waiters.

        :param value: Raw V3 payload bytes.
        """
        if not isinstance(value, (bytes, bytearray)):
            logger.error("Invalid V3 measurement response")
            return False

        payload = bytes(value)
        if len(payload) < 8:
            logger.error("Invalid V3 measurement payload")
            return False

        channel_mask = payload[0]
        fresh_mask = payload[1]
        valid_mask = payload[2]
        sample_period_ms = payload[3]
        sample_tick = (payload[4] | (payload[5] << 8)
                       | (payload[6] << 16) | (payload[7] << 24))
        channels = self._convert_channel(channel_mask)
        record_size = 8
        if (getattr(self, "_v3_header_len", V3_HEADER_LEN) == V3_LEGACY_HEADER_LEN
                and len(payload) == 8 + 4 * len(channels)):
            # Shipped 10-byte V3 firmware predates the hardware power field.
            record_size = 4
        elif len(payload) != 8 + 8 * len(channels):
            logger.error("Invalid measurement length; upgrade device firmware and SDK together")
            return False
        self._last_v3_status[CMD_GET_CHANNEL_MEASUREMENTS] = V3_STATUS_OK
        pos = 8
        updated = []
        with self._measurement_stream_condition:
            for ch in channels:
                self.channel_voltages[ch] = payload[pos] | (payload[pos + 1] << 8)
                self.channel_currents[ch] = payload[pos + 2] | (payload[pos + 3] << 8)
                if record_size == 8:
                    self.channel_powers[ch] = int.from_bytes(payload[pos + 4:pos + 8], "little") / 1000.0
                else:
                    self.channel_powers.pop(ch, None)
                self.channel_measurement_fresh[ch] = bool(fresh_mask & (1 << (ch - 1)))
                self.channel_measurement_valid[ch] = bool(valid_mask & (1 << (ch - 1)))
                self.channel_measurement_sample_tick[ch] = sample_tick
                updated.append(ch)
                logger.debug(f"V3 measurement: ch{ch} = {self.channel_voltages[ch]} mV, "
                             f"{self.channel_currents[ch]} mA, period={sample_period_ms} ms, "
                             f"tick={sample_tick}")
                pos += record_size

            if updated and update_stream:
                self._measurement_stream_tick = sample_tick
                self._measurement_stream_period_ms = sample_period_ms
                self._measurement_stream_seq += 1
                self._measurement_stream_received_at = time.monotonic()
                self._measurement_stream_condition.notify_all()
        return True

    def _handle_measurement_filter(self, channel, value):
        payload = value.get('payload', b'') if isinstance(value, dict) else b''
        self._filter_reply = payload[0] if len(payload) == 1 else 255
        if self._filter_reply in range(len(_capabilities._MEASUREMENT_FILTER_NAMES)):
            self.measurement_filter = self._filter_reply

    def _handle_measurement_rate(self, channel, value):
        data = value.get('payload', b'') if isinstance(value, dict) else b''
        self._sample_rate_reply = int.from_bytes(data, 'little') if len(data) == 2 else 0
        if 0 < self._sample_rate_reply <= 65535:
            self.measurement_sample_rate = self._sample_rate_reply

    def _handle_capture(self, channel, value):
        if not isinstance(value, dict):
            return
        payload = value.get('payload', b'')
        if not value.get('stream'):
            self._capture_reply = payload[0] if len(payload) == 1 else 255
            return
        try:
            batch = decode_measurement_capture_batch(payload)
        except ValueError:
            logger.warning('Invalid capture batch')
            return
        with self._measurement_stream_condition:
            self.capture_statistics = {k: batch[k] for k in ('drops', 'errors', 'duplicates')}
            self.measurement_filter = batch['filter']
            self.measurement_sample_rate = batch['sample_rate']
            for record in batch['records']:
                tick = record['refresh_us'] // 1000
                sample = {}
                for ch in range(1, 5):
                    v, a = record['voltage_mv'][ch-1], record['current_ma'][ch-1]
                    self.channel_voltages[ch], self.channel_currents[ch] = v, a
                    self.channel_measurement_valid[ch] = True
                    self.channel_measurement_fresh[ch] = True
                    self.channel_measurement_sample_tick[ch] = tick
                    sample[ch] = dict(voltage=v, current=a, valid=True, fresh=True,
                                      stale=False, sample_tick=tick, sample_period_ms=1000 // batch['sample_rate'],
                                      sample_time_us=record['refresh_us'],
                                      sequence=record['sequence'],
                                      conversion_count=record['conversion_count'],
                                      filter=batch['filter'])
                    if 'power_uw' in record:
                        sample[ch]['power'] = record['power_uw'][ch-1] / 1000.0  # mW
                        self.channel_powers[ch] = sample[ch]['power']
                        sample[ch]['power_source'] = 'hardware_instant'
                if len(self._capture_queue) >= 2048:
                    self._capture_queue.popleft()
                    self.measurement_queue_drops += 1
                self._capture_queue.append(sample)
                self._measurement_stream_seq += 1
                self._measurement_stream_tick = tick
                self._measurement_stream_period_ms = 1000 // batch['sample_rate']
            if batch['records']:
                self._measurement_stream_received_at = time.monotonic()
            self._measurement_stream_condition.notify_all()

    def _capture_stream(self, enabled, wait_ack=True):
        event = self.ack_events[CMD_LAB_CAPTURE]
        event.clear()
        self._capture_reply = None
        if enabled:
            with self._measurement_stream_condition:
                self._capture_queue.clear()
                self.measurement_queue_drops = 0
            self._capture_stream_enabled = True
        payload = [int(bool(enabled))]
        if self.supported_sample_rates() != (500,):
            payload.append(3)
        self._send_v3_packet(CMD_LAB_CAPTURE, payload)
        if not wait_ack:
            self._track_async_v3_request(CMD_LAB_CAPTURE)
        success = (not wait_ack or
                   (event.wait(self.com_timeout) and self._capture_reply == int(bool(enabled))))
        if not enabled or not success:
            self._capture_stream_enabled = False
            with self._measurement_stream_condition:
                self._capture_queue.clear()
                self._measurement_stream_condition.notify_all()
        return success
