# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Wire command identifiers, packet framing and response events."""

import threading
import time

from . import logger
from .errors import DeviceConnectionError


# --- Command codes -----------------------------------------------------------
CMD_GET_CHANNEL_POWER_STATUS        = 0x00
CMD_SET_CHANNEL_POWER               = 0x01
CMD_SET_CHANNEL_POWER_INTERLOCK     = 0x02  # select one powered channel, or turn all off
CMD_GET_CHANNEL_VOLTAGE             = 0x03  # V2 reply in mV
CMD_GET_CHANNEL_CURRENT             = 0x04  # V2 reply in mA
CMD_SET_CHANNEL_DATALINE            = 0x05  # set USB2 D+/D- data-line switch state
CMD_SET_OPERATE_MODE                = 0x06
CMD_GET_OPERATE_MODE                = 0x07
CMD_GET_CHANNEL_DATALINE_STATUS     = 0x08  # query USB2 D+/D- data-line switch state
CMD_SET_BUTTON_CONTROL              = 0x09
CMD_GET_BUTTON_CONTROL_STATUS       = 0x0A
CMD_SET_DEFAULT_POWER_STATUS        = 0x0B  # set boot/default VBUS power state
CMD_GET_DEFAULT_POWER_STATUS        = 0x0C  # query boot/default VBUS power state
CMD_SET_DEFAULT_DATALINE_STATUS     = 0x0D  # set boot/default USB2 data-line state
CMD_GET_DEFAULT_DATALINE_STATUS     = 0x0E  # query boot/default USB2 data-line state
CMD_SET_AUTO_RESTORE                = 0x0F  # enable or disable power-loss auto-restore

CMD_GET_AUTO_RESTORE_STATUS         = 0x10  # query power-loss auto-restore state
CMD_SET_DEVICE_ADDRESS              = 0x11
CMD_GET_DEVICE_ADDRESS              = 0x12
CMD_SET_CHANNEL_KEEP_CONNECTION     = 0x13
CMD_SET_CHANNEL_USB3_DATALINE       = 0x15
CMD_GET_CHANNEL_USB3_DATALINE_STATUS = 0x16
CMD_SET_CHANNEL_MAIN_POWER          = 0x17
CMD_GET_CHANNEL_CHARGE_MODE         = 0x19
CMD_GET_CHANNEL_MEASUREMENTS        = 0x1A  # V3 query/stream: voltage/current/power samples
CMD_GET_CHANNEL_OC_STATUS           = 0x1B  # query/unsolicited: channel=active_mask, value=latch_mask
CMD_CLEAR_CHANNEL_OC_LATCH          = 0x1C  # clear the sticky OC latch for a channel mask
CMD_IDENTIFY_DEVICE                 = 0x1D  # quick blink status LED to locate device
CMD_SET_CHANNEL_NAME                = 0x1E  # V3 payload: [channel(1-based), utf8 name]
CMD_GET_CHANNEL_NAME                = 0x1F  # V3 payload: request/response [channel(1-based), utf8 name]

CMD_SET_DEVICE_ALIAS                = 0x20  # V3 payload: utf8 alias
CMD_GET_DEVICE_ALIAS                = 0x21  # V3 payload response: utf8 alias
CMD_SET_UPSTREAM_HOST               = 0x22
CMD_GET_UPSTREAM_HOST               = 0x23
CMD_DEBUG_LOG                   = 0x24
CMD_GET_DEBUG_TEMPERATURE           = 0x25
CMD_SET_DEBUG_LOG_ENABLE            = 0x26
CMD_LAB_CAPTURE                     = 0x28  # USB3 RevB coherent snapshot batches
CMD_MEASUREMENT_FILTER              = 0x29  # 0=instant, 1=avg8, 2/3/4=avg8+SW16/32/64 (capability gated)
CMD_MEASUREMENT_RATE                = 0x2A  # Device-declared uint16 LE output sample rate
CMD_GET_CAPABILITIES                = 0x2B  # current V3: extensible binary capability profile V1
CMD_RESET_HUB                       = 0x2C  # V3 empty request/reply; capability-gated
CMD_SET_DEFAULT_USB3_DATALINE_STATUS = 0x2D
CMD_GET_DEFAULT_USB3_DATALINE_STATUS = 0x2E
CMD_REPORT_PORT_LINK                = 0x2F

CMD_ALERT_CONFIG                    = 0x30
CMD_GET_ALERT_STATUS                = 0x31
CMD_CLEAR_ALERT_LATCH               = 0x32
CMD_ALERT_EVENT_SUBSCRIPTION        = 0x33
CMD_ALERT_EVENT                     = 0x34
CMD_RESET_PROTECTION_TRIP           = 0x35
CMD_GET_CHANNEL_POWER_MASK          = 0x36  # V1: channel=low8, value=high8
CMD_GET_CHANNEL_USB2_DATALINE_MASK   = 0x37
CMD_GET_CHANNEL_USB3_DATALINE_MASK   = 0x38
CMD_GET_DEFAULT_POWER_MASK          = 0x39  # V1 request, V2 reply, two bits/channel
CMD_GET_DEFAULT_USB2_DATALINE_MASK   = 0x3A
CMD_GET_DEFAULT_USB3_DATALINE_MASK   = 0x3B
CMD_SET_UTC_TIME                    = 0x3C  # V3: volatile Unix time, uint32 LE
CMD_BC12                            = 0x3D


CMD_GET_PRODUCT_TYPE                = 0xF0
CMD_GET_MAX_CHANNELS                = 0xF1
CMD_GET_PROTOCOL_FORMAT             = 0xF2  # V1 bootstrap: reply channel=3, data=header length
CMD_REBOOT_MCU                      = 0xF7
CMD_GET_SERIAL_NO                   = 0xF9
CMD_FACTORY_RESET                   = 0xFC  # restore persistent settings to factory defaults
CMD_GET_FIRMWARE_VERSION            = 0xFD
CMD_GET_HARDWARE_VERSION            = 0xFE


# --- V3 framing constants ----------------------------------------------------
V3_MAGIC                            = (0x55, 0xAB, 0xCD, 0xEF)  # 4-byte SOF magic
V3_LEGACY_HEADER_LEN                = 10
V3_HEADER_LEN                       = 16   # request ID u16, status u8, reserved[3]
V3_MAX_DATA_LEN                     = 1024
V3_MAX_FRAME_LEN                    = V3_HEADER_LEN + V3_MAX_DATA_LEN
V3_FLAG_STREAM                      = 0x01
V3_FLAG_RESPONSE                    = 0x02
V3_FLAG_REQUEST                     = 0x04
V3_ASSEMBLY_TIMEOUT                 = 0.25
V3_MEAS_FLAG_FORCE_SAMPLE           = 0x01
V3_MEAS_FLAG_STREAM_ENABLE          = 0x02
V3_MEAS_FLAG_STREAM_DISABLE         = 0x04
V3_STATUS_OK                        = 0x00
V3_STATUS_UNSUPPORTED_COMMAND       = 0x01
V3_STATUS_UNSUPPORTED_FEATURE       = 0x02
V3_STATUS_INVALID_ARGUMENT          = 0x03
V3_STATUS_BUSY                      = 0x04
V3_STATUS_NOT_READY                 = 0x05
V3_STATUS_IO_ERROR                  = 0x06
V3_STATUS_INTERNAL_ERROR            = 0x07


ALERT_TYPES = ("overcurrent", "undercurrent", "overvoltage", "undervoltage", "overpower")

# --- Operating modes ---------------------------------------------------------
# Channels are addressed by 1-based number throughout the public API (e.g.
# set_channel_power(1, 2, state=1)); the wire-level bitmask is derived
# internally, so no per-channel constants are exposed.
OPERATE_MODE_NORMAL = 0
OPERATE_MODE_INTERLOCK = 1

# Product configuration bitmask; independent of product-type IDs.
SUBTYPE_NONE = 0x00
SUBTYPE_ADC = 0x01  # External high-precision ADC, not the MCU ADC.
SUBTYPE_ETH = 0x02


class _Codec:
    """
    Stateless V1/V2/V3 encoding and parsing, with shared checksum and sizing rules.
    """

    # Reply frames that use the 7-byte V2 framing (two payload bytes); every other
    # V1/V2 reply uses the 6-byte V1 framing. This is the per-command sizing table
    # the parser and the receive loop both consult.
    V2_REPLY_COMMANDS = (
        CMD_GET_DEFAULT_POWER_MASK, CMD_GET_DEFAULT_USB2_DATALINE_MASK,
        CMD_GET_DEFAULT_USB3_DATALINE_MASK,
        CMD_GET_CHANNEL_VOLTAGE, CMD_GET_CHANNEL_CURRENT,
        CMD_SET_DEFAULT_POWER_STATUS, CMD_SET_DEFAULT_DATALINE_STATUS,
        CMD_GET_DEFAULT_POWER_STATUS, CMD_GET_DEFAULT_DATALINE_STATUS,
    )

    @staticmethod
    def crc16(data):
        """Compute a CRC16 over ``data`` (poly 0x8005, init 0xFFFF), used by V3."""
        crc = 0xFFFF
        for byte in data:
            crc ^= byte
            for _ in range(8):
                if crc & 0x0001:
                    crc = (crc >> 1) ^ 0x8005
                else:
                    crc = crc >> 1
        return crc & 0xFFFF

    @staticmethod
    def encode_v1v2(cmd, channel_mask, data):
        """
        Build a V1/V2 bytearray ``55 5A | cmd | channel | data... | checksum``.

        ``channel_mask`` is the command-specific channel byte, not always a mask.
        ``data`` contains the payload bytes following it.
        """
        payload = [channel_mask] + list(data)
        packet = bytearray([0x55, 0x5A, cmd])
        packet.extend(payload)
        packet.append((cmd + sum(payload)) & 0xFF)
        return packet

    @staticmethod
    def encode_v3(cmd, payload=b"", *, header_len=V3_HEADER_LEN,
                  request_id=1, flags=V3_FLAG_REQUEST, status=V3_STATUS_OK):
        """Encode a V3 frame.

        CRC covers the whole header and payload, with bytes 8:10 zeroed.
        No inference from payload bytes or firmware version is performed.
        """
        if payload is None:
            payload = b""
        elif isinstance(payload, int):
            payload = bytes([payload])
        payload = bytes(payload)
        if header_len not in (V3_LEGACY_HEADER_LEN, V3_HEADER_LEN):
            raise ValueError("Unsupported V3 header length")
        if len(payload) > V3_MAX_DATA_LEN:
            raise ValueError(f"V3 payload too large: {len(payload)} > {V3_MAX_DATA_LEN}")
        if flags not in (V3_FLAG_REQUEST, V3_FLAG_RESPONSE, V3_FLAG_STREAM):
            raise ValueError("Exactly one V3 message type is required")
        if not 0 <= request_id <= 65535 or not 0 <= status <= 255:
            raise ValueError("Invalid V3 request ID or status")
        if flags == V3_FLAG_REQUEST and (not request_id or status):
            raise ValueError("Requests require a nonzero ID and zero status")
        if flags == V3_FLAG_STREAM and (request_id or status):
            raise ValueError("Events require zero ID and status")
        wire_flags = flags if header_len == V3_HEADER_LEN else (flags & V3_FLAG_STREAM)
        packet = bytearray([0x55, 0xAB, 0xCD, 0xEF, cmd & 255, wire_flags,
                            len(payload) & 255, len(payload) >> 8, 0, 0])
        if header_len == V3_HEADER_LEN:
            packet.extend([request_id & 255, request_id >> 8, status, 0, 0, 0])
        packet.extend(payload)
        crc = _Codec.crc16(packet)
        packet[8], packet[9] = crc & 255, crc >> 8
        return packet

    @staticmethod
    def parse_frame(data, *, header_len=V3_HEADER_LEN):
        """
        Parse one frame from the front of ``data`` (V1/V2/V3).

        :param data: Raw bytes received from the device.

        :returns: Tuple (cmd, channel, value, length) on success, else None when the
            buffer holds only a partial frame or the frame is invalid. For V3 frames,
            channel is 0 and value includes "v3", "stream", "payload";
            current V3 additionally supplies "request_id", "status", "flags".
        """
        if len(data) < 6:
            return None

        # Header format is selected once by the V1 bootstrap, never guessed.
        if data[:2] == bytes(V3_MAGIC[:2]):
            if header_len not in (V3_LEGACY_HEADER_LEN, V3_HEADER_LEN):
                return None
            if len(data) < header_len or data[:4] != bytes(V3_MAGIC):
                return None
            cmd, flags = data[4], data[5]
            data_length = data[6] | (data[7] << 8)
            if data_length > V3_MAX_DATA_LEN:
                return None
            total_length = header_len + data_length
            if len(data) < total_length:
                return None
            received_crc16 = data[8] | (data[9] << 8)
            crc_data = bytearray(data[:total_length])
            crc_data[8:10] = b"\0\0"
            if _Codec.crc16(crc_data) != received_crc16:
                return None
            result = {"v3": True, "stream": bool(flags & V3_FLAG_STREAM),
                      "payload": bytes(data[header_len:total_length])}
            if header_len == V3_HEADER_LEN:
                request_id = data[10] | (data[11] << 8)
                status = data[12]
                if flags not in (V3_FLAG_REQUEST, V3_FLAG_RESPONSE, V3_FLAG_STREAM):
                    return None
                if any(data[13:16]):
                    return None
                if flags == V3_FLAG_REQUEST and (not request_id or status):
                    return None
                if flags == V3_FLAG_STREAM and (request_id or status):
                    return None
                result.update(request_id=request_id, status=status, flags=flags)
            elif flags & ~V3_FLAG_STREAM:
                return None
            return cmd, 0, result, total_length

        # V1/V2 protocol: SOF 0x55 0x5A.
        if data[0] != 0x55 or data[1] != 0x5A:
            return None

        cmd = data[2]
        channel = data[3]

        if cmd in _Codec.V2_REPLY_COMMANDS:
            # V2 frame: two payload bytes.
            if len(data) < 7:
                return None
            value_0 = data[4]
            value_1 = data[5]
            checksum = data[6]
            if (cmd + channel + value_0 + value_1) & 0xFF != checksum:
                logger.debug(f"Invalid V2 checksum for channel {channel}")
                return None
            return (cmd, channel, [value_0, value_1], 7)

        # V1 frame: single payload byte.
        value = data[4]
        checksum = data[5]
        if (cmd + channel + value) & 0xFF != checksum:
            return None
        return (cmd, channel, value, 6)


class _FrameReader:
    """Incremental V1/V2/V3 framing with an idle timeout for partial frames."""

    def __init__(self, header_len=V3_HEADER_LEN, timeout=V3_ASSEMBLY_TIMEOUT):
        self.header_len = header_len
        self.timeout = timeout
        self.buffer = bytearray()
        self.last_byte_at = None
        self.discarded = 0

    def feed(self, data=b"", now=None):
        now = time.monotonic() if now is None else now
        if self.buffer and self.last_byte_at is not None and now - self.last_byte_at > self.timeout:
            # Drop the stale start, then search retained bytes for a later frame.
            del self.buffer[0]
            self.discarded += 1
            self.last_byte_at = now
        if data:
            self.buffer.extend(data)
            self.last_byte_at = now
        frames = []
        while len(self.buffer) >= 2:
            b = self.buffer
            if b[:2] == bytes(V3_MAGIC[:2]):
                if len(b) < 4:
                    break
                if b[:4] != bytes(V3_MAGIC):
                    del b[0]; self.discarded += 1
                    continue
                if len(b) < 10:
                    break
                length = b[6] | (b[7] << 8)
                if length <= V3_MAX_DATA_LEN and len(b) < self.header_len + length:
                    break
            elif b[:2] == b"\x55\x5a":
                if len(b) < 3:
                    break
                required = 7 if b[2] in _Codec.V2_REPLY_COMMANDS else 6
                if len(b) < required:
                    break
            else:
                del b[0]; self.discarded += 1
                continue
            parsed = _Codec.parse_frame(b, header_len=self.header_len)
            if parsed is None:
                del b[0]; self.discarded += 1
                continue
            frames.append(parsed)
            del b[:parsed[3]]
        return frames


class _CommandEvent(threading.Event):
    """Keep existing boolean APIs while distinguishing a rejection from timeout."""

    def __init__(self):
        super().__init__()
        self.protocol_status = V3_STATUS_OK
        self.response_ok = True
        self.on_timeout = None

    def clear(self):
        self.on_timeout = None
        self.protocol_status = V3_STATUS_OK
        self.response_ok = True
        super().clear()

    def wait(self, timeout=None):
        completed = super().wait(timeout)
        if not completed and self.on_timeout is not None:
            self.on_timeout()
        return completed and self.protocol_status == V3_STATUS_OK and self.response_ok


def detect_v3_header_length(port, timeout=0.3):
    """Read-only V1 discovery for raw tools that exclusively own ``port``.

    Devices without current V3 discovery use the compatibility path.
    Use before starting a stream. Normal SDK connections negotiate internally.
    """
    port.write(_Codec.encode_v1v2(CMD_GET_PROTOCOL_FORMAT, 0, [0]))
    reader = _FrameReader(header_len=V3_LEGACY_HEADER_LEN)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for cmd, channel, value, _ in reader.feed(port.read(max(1, port.in_waiting))):
            if cmd == CMD_GET_PROTOCOL_FORMAT:
                if (channel, value) == (3, V3_HEADER_LEN):
                    return V3_HEADER_LEN
                if (channel, value) == (255, 255):
                    return V3_LEGACY_HEADER_LEN
                raise DeviceConnectionError("Unsupported protocol discovery response")
    return V3_LEGACY_HEADER_LEN
