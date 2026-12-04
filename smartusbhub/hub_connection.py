# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Serial and TCP connections, receive dispatch and the SmartUSBHub device interface."""

# Keep historical module-level imports available to applications.
import os
import time
import atexit
import hashlib
import json
import copy
import logging
import re
import warnings
import weakref
import tempfile
import threading
from collections import deque
from functools import wraps

import serial
import serial.tools.list_ports

from . import logger
from . import _capability_decoder as _capabilities
from ._command_lock import synchronized
from ._product_catalog import (
    PRODUCT_CATALOG, PRODUCT_TYPE_TABLE, _LEGACY_PRODUCT_CAPABILITIES,
)
from ._device_protocol import (
    ALERT_TYPES, CMD_ALERT_CONFIG, CMD_ALERT_EVENT, CMD_ALERT_EVENT_SUBSCRIPTION, CMD_BC12,
    CMD_CLEAR_ALERT_LATCH, CMD_CLEAR_CHANNEL_OC_LATCH, CMD_DEBUG_LOG, CMD_FACTORY_RESET,
    CMD_GET_ALERT_STATUS, CMD_GET_AUTO_RESTORE_STATUS, CMD_GET_BUTTON_CONTROL_STATUS,
    CMD_GET_CAPABILITIES, CMD_GET_CHANNEL_CHARGE_MODE, CMD_GET_CHANNEL_CURRENT,
    CMD_GET_CHANNEL_DATALINE_STATUS, CMD_GET_CHANNEL_MEASUREMENTS, CMD_GET_CHANNEL_NAME,
    CMD_GET_CHANNEL_OC_STATUS, CMD_GET_CHANNEL_POWER_MASK, CMD_GET_CHANNEL_POWER_STATUS,
    CMD_GET_CHANNEL_USB2_DATALINE_MASK, CMD_GET_CHANNEL_USB3_DATALINE_MASK,
    CMD_GET_CHANNEL_USB3_DATALINE_STATUS, CMD_GET_CHANNEL_VOLTAGE, CMD_GET_DEBUG_TEMPERATURE,
    CMD_GET_DEFAULT_DATALINE_STATUS, CMD_GET_DEFAULT_POWER_MASK, CMD_GET_DEFAULT_POWER_STATUS,
    CMD_GET_DEFAULT_USB2_DATALINE_MASK, CMD_GET_DEFAULT_USB3_DATALINE_MASK,
    CMD_GET_DEFAULT_USB3_DATALINE_STATUS, CMD_GET_DEVICE_ADDRESS, CMD_GET_DEVICE_ALIAS,
    CMD_GET_FIRMWARE_VERSION, CMD_GET_HARDWARE_VERSION,
    CMD_GET_MAX_CHANNELS, CMD_GET_OPERATE_MODE, CMD_GET_PRODUCT_TYPE,
    CMD_GET_PROTOCOL_FORMAT, CMD_GET_SERIAL_NO, CMD_GET_UPSTREAM_HOST, CMD_IDENTIFY_DEVICE,
    CMD_LAB_CAPTURE, CMD_MEASUREMENT_FILTER, CMD_MEASUREMENT_RATE, CMD_REBOOT_MCU,
    CMD_REPORT_PORT_LINK, CMD_RESET_HUB, CMD_RESET_PROTECTION_TRIP, CMD_SET_AUTO_RESTORE,
    CMD_SET_BUTTON_CONTROL, CMD_SET_CHANNEL_DATALINE, CMD_SET_CHANNEL_KEEP_CONNECTION,
    CMD_SET_CHANNEL_MAIN_POWER, CMD_SET_CHANNEL_NAME, CMD_SET_CHANNEL_POWER,
    CMD_SET_CHANNEL_POWER_INTERLOCK, CMD_SET_CHANNEL_USB3_DATALINE, CMD_SET_DEBUG_LOG_ENABLE,
    CMD_SET_DEFAULT_DATALINE_STATUS, CMD_SET_DEFAULT_POWER_STATUS,
    CMD_SET_DEFAULT_USB3_DATALINE_STATUS, CMD_SET_DEVICE_ADDRESS, CMD_SET_DEVICE_ALIAS,
    CMD_SET_OPERATE_MODE, CMD_SET_UPSTREAM_HOST, CMD_SET_UTC_TIME, OPERATE_MODE_INTERLOCK,
    OPERATE_MODE_NORMAL, SUBTYPE_ADC, SUBTYPE_ETH, SUBTYPE_NONE, V3_ASSEMBLY_TIMEOUT,
    V3_FLAG_REQUEST, V3_FLAG_RESPONSE, V3_FLAG_STREAM, V3_HEADER_LEN, V3_LEGACY_HEADER_LEN,
    V3_MAGIC, V3_MAX_DATA_LEN, V3_MAX_FRAME_LEN, V3_MEAS_FLAG_FORCE_SAMPLE,
    V3_MEAS_FLAG_STREAM_DISABLE, V3_MEAS_FLAG_STREAM_ENABLE, V3_STATUS_BUSY,
    V3_STATUS_INTERNAL_ERROR, V3_STATUS_INVALID_ARGUMENT, V3_STATUS_IO_ERROR,
    V3_STATUS_NOT_READY, V3_STATUS_OK, V3_STATUS_UNSUPPORTED_COMMAND,
    V3_STATUS_UNSUPPORTED_FEATURE, _Codec, _CommandEvent, _FrameReader,
    detect_v3_header_length,
)
from .device_capabilities import _DeviceCapabilities
from .device_control import _DeviceControl
from .device_identity import _DeviceIdentity
from .errors import (
    DeviceConnectionError, FeatureNotSupportedError,
    FirmwareUpdateRecommendedWarning, LegacyAPIWarning, PortBusyError, PortPermissionError,
    SmartUSBHubError, _warn_legacy_api,
)
from .port_control import _PortControl
from .port_measurements import _PortMeasurements, decode_measurement_capture_batch, decode_usb3_capture_batch
from .protection_and_alerts import _ProtectionAndAlerts
from .startup_settings import _StartupSettings


# Detect file-lock backends; Windows uses a named mutex in _PortLock.acquire.
# Define both flags so either can be checked regardless of the available backend.
HAS_FCNTL = False
HAS_MSVCRT = False
try:
    import fcntl
    HAS_FCNTL = True
except ImportError:
    try:
        import msvcrt
        HAS_MSVCRT = True
    except ImportError:
        pass


class _PortLock:
    """
    Coordinate serial-port ownership across cooperating processes.

    Windows uses a named mutex and falls back to OS serial-port exclusivity if
    mutex creation is unavailable. Other platforms use the available file-lock
    backend, normally ``fcntl`` on Unix/macOS. Without a backend, only the
    caller's in-process port registry provides this coordination check.
    """

    _locks = {}        # {port: ("mutex", HANDLE) on Windows, file handle elsewhere}
    _lock_dir = None   # lock-file directory (lazily created)

    @classmethod
    def _get_lock_dir(cls):
        """Return the absolute lock-file directory, creating it if needed."""
        if cls._lock_dir is None:
            cls._lock_dir = os.path.join(tempfile.gettempdir(), 'smartusbhub_locks')
            os.makedirs(cls._lock_dir, exist_ok=True)
        return cls._lock_dir

    @classmethod
    def _check_process_exists(cls, pid):
        """Return whether the OS probe confirms that ``pid`` exists."""
        try:
            if os.name == 'nt':
                import ctypes
                kernel32 = ctypes.windll.kernel32
                handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
                if handle:
                    kernel32.CloseHandle(handle)
                    return True
                return False
            os.kill(pid, 0)  # signal 0 only probes for existence
            return True
        except (OSError, ProcessLookupError, AttributeError):
            return False

    @classmethod
    def _clear_stale_lock(cls, lock_file_path):
        """Try to remove a lock file whose recorded owner appears to have exited."""
        if not os.path.exists(lock_file_path):
            return
        try:
            with open(lock_file_path, 'r') as f:
                pid_str = f.read().strip()
            if pid_str.isdigit() and not cls._check_process_exists(int(pid_str)):
                logger.debug(f"Removing stale lock file {lock_file_path}")
                os.remove(lock_file_path)
        except Exception as e:
            logger.debug(f"Error inspecting lock file {lock_file_path}: {e}")

    @classmethod
    def acquire(cls, port):
        """
        Try to acquire the platform's non-blocking port coordination lock.

        File-lock contention triggers a stale-PID cleanup attempt and one retry.
        Windows mutex setup failures fall back to OS serial-port exclusivity.

        :param port: Serial port name.

        :returns: True if acquired or using a fallback, False on contention or error.
        """
        if port in cls._locks:
            return True

        safe_port_name = port.replace('/', '_').replace('\\', '_').replace(':', '_')

        # msvcrt.locking() is unreliable inside some PyInstaller onefile builds
        # on Windows and can raise EINVAL for an otherwise valid lock file. A
        # named kernel mutex provides the exact lifetime semantics needed here:
        # it exists while this process keeps the handle open and is reclaimed
        # automatically if the process exits or crashes.
        if os.name == 'nt':
            try:
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel32.CreateMutexW.argtypes = (
                    wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
                kernel32.CreateMutexW.restype = wintypes.HANDLE
                kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
                kernel32.CloseHandle.restype = wintypes.BOOL

                mutex_name = f'Local\\SmartUSBHub_Port_{safe_port_name.upper()}'
                # CreateMutexW documents ERROR_ALREADY_EXISTS via last-error.
                # Clear any stale thread-local value first so a previous Win32
                # call cannot make a newly created mutex look pre-existing.
                ctypes.set_last_error(0)
                handle = kernel32.CreateMutexW(None, False, mutex_name)
                if not handle:
                    error_code = ctypes.get_last_error()
                    logger.warning(
                        "Failed to create Windows port mutex %s: winerror=%s; "
                        "falling back to the OS serial-port exclusivity check",
                        mutex_name, error_code)
                    # Never reject a usable COM port because the optional
                    # coordination layer failed. Windows CreateFile (used by
                    # pyserial) still opens COM ports exclusively and remains
                    # the authoritative busy-port check.
                    return True
                if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
                    kernel32.CloseHandle(handle)
                    logger.warning("Port %s is locked by another process", port)
                    return False

                cls._locks[port] = ('mutex', handle)
                logger.debug("Acquired Windows mutex %s for port %s", mutex_name, port)
                return True
            except Exception as e:
                logger.warning(
                    "Windows mutex unavailable for port %s: %r; falling back "
                    "to the OS serial-port exclusivity check", port, e)
                return True

        lock_file_path = os.path.join(cls._get_lock_dir(), f'{safe_port_name}.lock')

        if not HAS_FCNTL and not HAS_MSVCRT:
            logger.warning("File locking is unsupported on this platform; "
                           "falling back to a process-local check only.")
            return True

        for attempt in (0, 1):
            # Retry once after attempting stale-lock cleanup; the file may remain.
            try:
                lock_file = open(lock_file_path, 'a+')
                try:
                    if HAS_FCNTL:
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    else:
                        lock_file.seek(0)
                        if os.path.getsize(lock_file_path) == 0:
                            lock_file.write('0')
                            lock_file.flush()
                        lock_file.seek(0)
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                except (IOError, OSError):
                    lock_file.close()
                    if attempt == 0:
                        cls._clear_stale_lock(lock_file_path)
                        continue
                    logger.warning(f"Port {port} is locked by another process")
                    return False

                cls._locks[port] = lock_file
                lock_file.seek(0)
                lock_file.truncate()
                lock_file.write(str(os.getpid()))
                lock_file.flush()
                logger.debug(f"Acquired file lock for port {port}")
                return True
            except Exception as e:
                logger.error(f"Failed to acquire lock for port {port}: {e}")
                return False
        return False

    @classmethod
    def release(cls, port):
        """Release the held mutex or file lock for ``port``, if any."""
        lock_handle = cls._locks.pop(port, None)
        if lock_handle is None:
            return
        if isinstance(lock_handle, tuple) and lock_handle[0] == 'mutex':
            try:
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
                kernel32.CloseHandle.restype = wintypes.BOOL
                if not kernel32.CloseHandle(lock_handle[1]):
                    logger.error(
                        "Failed to release Windows mutex for port %s: winerror=%s",
                        port, ctypes.get_last_error())
                else:
                    logger.debug("Released Windows mutex for port %s", port)
            except Exception as e:
                logger.error("Failed to release Windows mutex for port %s: %r", port, e)
            return

        lock_file = lock_handle
        try:
            if HAS_FCNTL:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            elif HAS_MSVCRT:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            lock_file.close()
            logger.debug(f"Released file lock for port {port}")
        except Exception as e:
            logger.error(f"Failed to release lock for port {port}: {e}")


class SmartUSBHub(
    _PortControl, _PortMeasurements, _ProtectionAndAlerts, _StartupSettings,
    _DeviceControl, _DeviceIdentity, _DeviceCapabilities,
):
    """
    High-level interface to an industrial Smart USB Hub over its USB CDC
    serial port.

    Provides per-port control of power and data connections, voltage/current
    monitoring, default-state configuration and factory reset. Suitable for
    automated test systems and hardware development.

    Instances may be used as context managers; the device is disconnected on exit:

    .. code-block:: python

       with SmartUSBHub(port) as hub:
           hub.set_channel_power(1, state=1)
    """

    # Process-local registry of open ports and their device addresses. Used to
    # detect double-open within a process; cross-process coordination lives in
    # ``_PortLock``.
    _lifecycle_lock = threading.RLock()
    _connected_ports = set()
    _connected_addresses = {}        # {port: address}
    _instances = weakref.WeakSet()   # live instances, for atexit cleanup

    # Commands that the device acknowledges and that the host may wait on.
    _ACK_COMMANDS = (
        CMD_GET_DEFAULT_POWER_MASK, CMD_GET_DEFAULT_USB2_DATALINE_MASK,
        CMD_GET_DEFAULT_USB3_DATALINE_MASK,
        CMD_GET_CHANNEL_POWER_MASK, CMD_GET_CHANNEL_USB2_DATALINE_MASK,
        CMD_GET_CHANNEL_USB3_DATALINE_MASK,
        CMD_GET_OPERATE_MODE, CMD_SET_OPERATE_MODE,
        CMD_SET_CHANNEL_KEEP_CONNECTION, CMD_SET_CHANNEL_MAIN_POWER,
        CMD_GET_CHANNEL_CHARGE_MODE, CMD_SET_CHANNEL_POWER, CMD_GET_CHANNEL_POWER_STATUS,
        CMD_SET_CHANNEL_POWER_INTERLOCK,
        CMD_GET_CHANNEL_VOLTAGE, CMD_GET_CHANNEL_CURRENT,
        CMD_GET_CHANNEL_MEASUREMENTS,
        CMD_LAB_CAPTURE, CMD_MEASUREMENT_FILTER,
        CMD_MEASUREMENT_RATE, CMD_GET_CAPABILITIES, CMD_BC12, CMD_REPORT_PORT_LINK, CMD_RESET_HUB, CMD_SET_UTC_TIME,
        CMD_SET_DEFAULT_USB3_DATALINE_STATUS, CMD_GET_DEFAULT_USB3_DATALINE_STATUS,
        CMD_ALERT_CONFIG, CMD_GET_ALERT_STATUS, CMD_CLEAR_ALERT_LATCH,
        CMD_ALERT_EVENT_SUBSCRIPTION, CMD_RESET_PROTECTION_TRIP,
        CMD_GET_CHANNEL_OC_STATUS, CMD_CLEAR_CHANNEL_OC_LATCH,
        CMD_IDENTIFY_DEVICE,
        CMD_SET_CHANNEL_NAME, CMD_GET_CHANNEL_NAME,
        CMD_SET_DEVICE_ALIAS, CMD_GET_DEVICE_ALIAS,
        CMD_SET_UPSTREAM_HOST, CMD_GET_UPSTREAM_HOST,
        CMD_SET_DEBUG_LOG_ENABLE, CMD_GET_DEBUG_TEMPERATURE,
        CMD_SET_CHANNEL_USB3_DATALINE, CMD_GET_CHANNEL_USB3_DATALINE_STATUS,
        CMD_SET_CHANNEL_DATALINE, CMD_GET_CHANNEL_DATALINE_STATUS,
        CMD_SET_BUTTON_CONTROL, CMD_GET_BUTTON_CONTROL_STATUS,
        CMD_SET_DEFAULT_POWER_STATUS, CMD_GET_DEFAULT_POWER_STATUS,
        CMD_SET_DEFAULT_DATALINE_STATUS, CMD_GET_DEFAULT_DATALINE_STATUS,
        CMD_SET_AUTO_RESTORE, CMD_GET_AUTO_RESTORE_STATUS,
        CMD_SET_DEVICE_ADDRESS, CMD_GET_DEVICE_ADDRESS,
        CMD_REBOOT_MCU, CMD_GET_PRODUCT_TYPE, CMD_GET_MAX_CHANNELS,
        CMD_GET_SERIAL_NO, CMD_FACTORY_RESET, CMD_GET_PROTOCOL_FORMAT,
        CMD_GET_FIRMWARE_VERSION, CMD_GET_HARDWARE_VERSION,
    )

    # Wire framing tables live on the codec; alias here so the receive loop's
    # frame-sizing (``self._V2_REPLY_COMMANDS``) reads the same single source.
    _V2_REPLY_COMMANDS = _Codec.V2_REPLY_COMMANDS

    _STATUS_MASK_QUERIES = {
        CMD_GET_CHANNEL_POWER_MASK: (CMD_GET_CHANNEL_POWER_STATUS, "channel_power_status"),
        CMD_GET_CHANNEL_USB2_DATALINE_MASK: (CMD_GET_CHANNEL_DATALINE_STATUS, "channel_dataline_status"),
        CMD_GET_CHANNEL_USB3_DATALINE_MASK: (CMD_GET_CHANNEL_USB3_DATALINE_STATUS, "channel_usb3_dataline_status"),
    }

    _DEFAULT_MASK_QUERIES = {
        CMD_GET_DEFAULT_POWER_MASK: (
            CMD_GET_DEFAULT_POWER_STATUS, "channel_default_power_flag", "channel_default_power_status"),
        CMD_GET_DEFAULT_USB2_DATALINE_MASK: (
            CMD_GET_DEFAULT_DATALINE_STATUS, "channel_default_dataline_flag", "channel_default_dataline_status"),
        CMD_GET_DEFAULT_USB3_DATALINE_MASK: (
            CMD_GET_DEFAULT_USB3_DATALINE_STATUS, "channel_default_usb3_data_flag", "channel_default_usb3_data_status"),
    }

    # Connection lifecycle and discovery

    def __init__(self, port):
        """
        Open a Smart USB Hub on the given serial port and read its identity.

        Acquires a process-local and cross-process lock on the port, opens the
        serial link at 115200 baud, starts the background receive thread and
        queries device information. The constructor blocks until the device
        identity is read or the attempt times out.

        :param port: Serial port name (e.g. "/dev/ttyUSB0" or "COM3").

        :raises PortBusyError: If the port is already in use by another instance or process.

        :raises DeviceConnectionError: If the device does not respond during setup.

        :raises serial.SerialException: For other serial-layer failures.
        """
        self.port = port
        self._tcp_transport = isinstance(port, str) and port.startswith('socket://')
        self.name = f"smarthub_id:{port.split('/')[-1]}"

        with self._lifecycle_lock:
            if port in SmartUSBHub._connected_ports:
                raise PortBusyError(
                    f"Port {port} is already in use by another SmartUSBHub instance. "
                    f"Disconnect the existing instance first or use a different port.")

            if not self._acquire_port_lock(port):
                raise PortBusyError(
                    f"Port {port} is already in use by another process. "
                    f"Disconnect the existing connection first or use a different port.")

            try:
                if self._tcp_transport:
                    self.ser = serial.serial_for_url(port, 115200, timeout=0.5, write_timeout=2)
                    # T0 has no session-boundary notification on its UART.
                    # Let the MCU expire any incomplete prior connection frame.
                    time.sleep(0.6)
                    self.ser.reset_input_buffer()
                else:
                    self.ser = serial.Serial(port, 115200, timeout=0.5)
                SmartUSBHub._connected_ports.add(port)
                SmartUSBHub._instances.add(self)
            except serial.SerialException as e:
                self._release_port_lock(port)
                msg = str(e).lower()
                if "permission denied" in msg or "operation not permitted" in msg:
                    raise PortPermissionError(
                        f"Permission denied while opening port {port}.")
                if ("resource busy" in msg or "device or resource busy" in msg
                        or "access is denied" in msg):
                    raise PortBusyError(
                        f"Port {port} is already in use. Disconnect the existing connection first.")
                raise

        # Default ACK timeout; refined per product model once the type is known.
        self.com_timeout = 0.5 if self._tcp_transport else 0.1
        logger.info(f"SmartUSBHub initialized on port {self.port}")

        # One ACK Event per command; the receive thread sets it when a matching
        # frame arrives and the calling thread waits on it.
        self.ack_events = {cmd: _CommandEvent() for cmd in self._ACK_COMMANDS}
        self.callbacks = {cmd: None for cmd in self.ack_events}
        self.callbacks[CMD_DEBUG_LOG] = None
        self.callbacks[CMD_ALERT_EVENT] = None
        self._alert_replies = {}
        self.last_alert_event = None

        # Maps an incoming command code to the handler that updates cached state.
        self._frame_handlers = {
            CMD_SET_CHANNEL_POWER: self._handle_set_channel_power_status,
            CMD_GET_CHANNEL_POWER_STATUS: self._handle_get_channel_power_status,
            CMD_SET_CHANNEL_POWER_INTERLOCK: self._handle_power_interlock_control,
            CMD_GET_CHANNEL_OC_STATUS: self._handle_oc_status,
            CMD_CLEAR_CHANNEL_OC_LATCH: self._handle_oc_status,
            CMD_GET_CHANNEL_VOLTAGE: self._handle_get_channel_voltage,
            CMD_GET_CHANNEL_CURRENT: self._handle_get_channel_current,
            CMD_GET_CHANNEL_MEASUREMENTS: self._handle_get_channel_measurements,
            CMD_LAB_CAPTURE: self._handle_capture,
            CMD_MEASUREMENT_FILTER: self._handle_measurement_filter,
            CMD_BC12: self._handle_bc12,
            CMD_MEASUREMENT_RATE: self._handle_measurement_rate,
            CMD_GET_CAPABILITIES: self._handle_capabilities,
            CMD_SET_DEFAULT_USB3_DATALINE_STATUS: self._handle_default_usb3_response,
            CMD_GET_DEFAULT_USB3_DATALINE_STATUS: self._handle_default_usb3_response,
            CMD_ALERT_CONFIG: self._handle_alert_response,
            CMD_GET_ALERT_STATUS: self._handle_alert_response,
            CMD_CLEAR_ALERT_LATCH: self._handle_alert_response,
            CMD_ALERT_EVENT_SUBSCRIPTION: self._handle_alert_response,
            CMD_RESET_PROTECTION_TRIP: self._handle_alert_response,
            CMD_ALERT_EVENT: self._handle_alert_event,
            CMD_SET_CHANNEL_DATALINE: self._handle_set_channel_dataline,
            CMD_IDENTIFY_DEVICE: self._handle_identify_device,
            CMD_SET_CHANNEL_NAME: self._handle_channel_name,
            CMD_GET_CHANNEL_NAME: self._handle_channel_name,
            CMD_SET_DEVICE_ALIAS: self._handle_device_alias,
            CMD_GET_DEVICE_ALIAS: self._handle_device_alias,
            CMD_GET_CHANNEL_DATALINE_STATUS: self._handle_get_channel_dataline,
            CMD_SET_BUTTON_CONTROL: self._handle_set_button_control,
            CMD_GET_BUTTON_CONTROL_STATUS: self._handle_get_button_control,
            CMD_SET_DEFAULT_POWER_STATUS: self._handle_set_default_power_status,
            CMD_GET_DEFAULT_POWER_STATUS: self._handle_get_default_power_status,
            CMD_SET_DEFAULT_DATALINE_STATUS: self._handle_set_default_dataline_status,
            CMD_GET_DEFAULT_DATALINE_STATUS: self._handle_get_default_dataline_status,
            CMD_SET_AUTO_RESTORE: self._handle_set_auto_restore,
            CMD_GET_AUTO_RESTORE_STATUS: self._handle_get_auto_restore_status,
            CMD_GET_OPERATE_MODE: self._handle_get_operate_mode,
            CMD_SET_OPERATE_MODE: self._handle_set_operate_mode,
            CMD_SET_CHANNEL_USB3_DATALINE: self._handle_usb3_dataline,
            CMD_GET_CHANNEL_USB3_DATALINE_STATUS: self._handle_usb3_dataline,
            CMD_SET_UPSTREAM_HOST: self._handle_upstream_host,
            CMD_GET_UPSTREAM_HOST: self._handle_upstream_host,
            CMD_SET_DEVICE_ADDRESS: self._handle_set_device_address,
            CMD_GET_DEVICE_ADDRESS: self._handle_get_device_address,
            CMD_REBOOT_MCU: self._handle_reboot_mcu,
            CMD_FACTORY_RESET: self._handle_factory_reset,
            CMD_GET_FIRMWARE_VERSION: self._handle_firmware_version,
            CMD_GET_HARDWARE_VERSION: self._handle_hardware_version,
            CMD_GET_PRODUCT_TYPE: self._handle_product_type,
            CMD_GET_MAX_CHANNELS: self._handle_get_max_channels,
            CMD_GET_SERIAL_NO: self._handle_serial_no,
            CMD_GET_PROTOCOL_FORMAT: self._handle_protocol_format,
        }

        # Public commands may compose other synchronized commands (for example
        # power-on checks/resets protection). Keep cross-thread serialization
        # while allowing those calls to reenter on the owning thread.
        self.lock = threading.RLock()
        self._send_lock = threading.Lock()  # serializes raw serial writes
        self._v3_lock = threading.RLock()
        self._v3_header_len = V3_LEGACY_HEADER_LEN
        self._v3_protocol_known = False
        self._v3_next_id = int.from_bytes(os.urandom(2), "little") or 1
        self._v3_pending = {}
        self._v3_async_deadlines = {}
        self._v3_recent_ids = {}
        self._v3_recent_order = deque()
        self.last_protocol_error = None

        # Limit bursts of writes; callers wait for replies without a fixed settle delay.
        self._last_send_time = 0
        self._min_send_interval = 0.001   # >= 1 ms between writes (burst guard)
        self._mcu_response_wait = 0.000   # no settle; the reply is awaited explicitly
        # A nonzero receive poll interval avoids busy-spinning; shorter intervals
        # reduce reply-detection latency at the cost of more CPU wakeups.
        self._rx_poll_interval = 0.001

        self.disconnect_callback = None

        # Cached device identity / configuration.
        self.hardware_version = None
        self.revision = None
        self.firmware_version = None
        self.firmware_version_major = None
        self.firmware_version_minor = None
        self.product_type = None
        self.max_channels = None
        self.serial_no = None
        self.operate_mode = None
        self.auto_restore_status = None
        self.button_control_status = None
        self.device_address = None
        self.device_alias = ""

        # Cached per-channel state, keyed by 1-based channel number.
        self.channel_default_power_flag = {}
        self.channel_default_power_status = {}
        self.channel_names = {}
        self.channel_default_dataline_flag = {}
        self.channel_default_dataline_status = {}
        self.channel_default_usb3_data_flag = {}
        self.channel_default_usb3_data_status = {}
        self.channel_charge_modes = {}
        self.channel_power_status = {}
        self.channel_dataline_status = {}
        self.channel_usb3_dataline_status = {}
        self.channel_oc_active = {}   # {ch: bool} current FLAG# state
        self.channel_oc_latch = {}    # {ch: bool} sticky latch, cleared by command
        self.channel_voltages = {}
        self.channel_currents = {}
        self.channel_powers = {}
        self.channel_measurement_fresh = {}
        self.channel_measurement_valid = {}
        self.channel_measurement_sample_tick = {}

        # Signalled by the receive thread after every dispatched frame, so a
        # caller can wait for content-based completion (e.g. a multi-channel read
        # collecting one reply frame per channel) instead of a fixed settle delay.
        self._frame_condition = threading.Condition()

        # V3 measurement-stream bookkeeping.
        self._measurement_stream_condition = threading.Condition()
        self._measurement_stream_seq = 0
        self._measurement_stream_received_at = None
        self._measurement_stream_tick = None
        self._measurement_stream_period_ms = None
        self._capture_stream_enabled = False
        self._capture_queue = deque()
        self.measurement_queue_drops = 0
        self.capture_statistics = {}
        self.measurement_filter = 0
        self.measurement_sample_rate = 250
        self._sample_rate_reply = None
        self._capture_reply = None
        self._filter_reply = None
        self._last_v3_status = {}
        self._device_capabilities = None
        self._capabilities_checked = False
        self._protocol_upgrade_warned = False
        self._capability_query_section = None
        self._capability_details_loaded = set()

        # Consecutive ACK failures before an MCU recovery is attempted.
        self._consecutive_failures = 0
        self._max_consecutive_failures = 5

        try:
            self._start()
            # Allow a previous partial command to time out in the MCU parser.
            time.sleep(0.15)
            self.get_device_info()

            if self.operate_mode is None:
                logger.error("Failed to read operate mode; device is not responding.")
                raise DeviceConnectionError(
                    f"Device on port {self.port} did not respond to the operate-mode query. "
                    f"The port may not be a SmartUSBHub, or the device is unresponsive.")

            self._sync_clock_on_connect()
            if self.device_address is not None:
                SmartUSBHub._connected_addresses[port] = self.device_address

            logger.info("Hardware version: %s, revision: %s", self.hardware_version, self.revision)
            logger.info(f"Firmware version: {self.get_firmware_version_string()}")
            logger.info(f"Operate mode: {'normal' if self.operate_mode == 0 else 'interlock'}")
            logger.info(f"Button control: {'enabled' if self.button_control_status == 1 else 'disabled'}")
        except Exception:
            self.disconnect()
            raise

    @classmethod
    def connect(cls, port):
        """Open a serial connection and synchronize UTC on supporting firmware."""
        return cls(port)

    @classmethod
    def connect_tcp(cls, host, port=8234):
        """Connect to an Ethernet-capable hub's TCP server (one client).

        The current module profile permits one active TCP client. Disconnect
        this instance before firmware update. Local locks are not a distributed
        control lease; use only on a trusted device-control LAN.
        """
        if not isinstance(host, str) or not host or any(c in host for c in '/?#@ []'):
            raise ValueError("host must be a hostname or IP address")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("TCP port must be 1..65535")
        authority = '[' + host + ']' if ':' in host else host
        return cls('socket://' + authority + ':' + str(port))

    @classmethod
    def scan_available_ports(cls):
        """
        Scan for serial ports whose USB VID/PID match a Smart USB Hub.

        :returns: List of matching port device names.
        """
        return [p.device for p in serial.tools.list_ports.comports()
                if p.vid == 0x1A86 and p.pid == 0xfe0c]

    @classmethod
    def scan_candidates(cls):
        """
        Return structured operating-system metadata for SmartUSBHub CMD ports.

        This method only enumerates USB serial devices; it never opens a port or
        changes device state.  Fields unavailable on a platform are returned as
        ``None``.

        :returns: List of dictionaries containing port, VID/PID and USB
            descriptor metadata.
        """
        candidates = []
        for item in serial.tools.list_ports.comports():
            if item.vid != 0x1A86 or item.pid != 0xfe0c:
                continue
            candidates.append({
                "port": item.device,
                "vid": item.vid,
                "pid": item.pid,
                "serial": getattr(item, "serial_number", None),
                "manufacturer": getattr(item, "manufacturer", None),
                "product": getattr(item, "product", None),
                "description": getattr(item, "description", None),
                "location": getattr(item, "location", None),
                "interface": getattr(item, "interface", None),
                "hwid": getattr(item, "hwid", None),
            })
        candidates.sort(key=lambda value: value["port"])
        return candidates

    @classmethod
    def scan_and_connect(cls, exclude_ports=None, device_address=None):
        """
        Scan for Smart USB Hub devices and connect to the first valid one.

        :param exclude_ports: Set of ports to skip; defaults to ports already connected.

        :param device_address: If given, only connect to a device reporting this address. Note: addresses default to 0, so multiple devices may share one; prefer selecting by port. See :meth:`scan_and_connect_by_address`.

        :returns: A connected SmartUSBHub instance, or None if none was found.
        """
        if exclude_ports is None:
            exclude_ports = cls._connected_ports.copy()

        for port_info in serial.tools.list_ports.comports():
            port_name = port_info.device
            if port_name in exclude_ports:
                logger.debug(f"Skipping already connected port {port_name}")
                continue
            if port_info.vid != 0x1A86 or port_info.pid != 0xfe0c:
                continue

            logger.debug(f"Trying to connect to port {port_name}")
            try:
                hub = cls(port_name)
                if device_address is not None and hub.device_address != device_address:
                    logger.debug(f"Address mismatch on {port_name}: "
                                 f"expected {device_address:#04x}, got {hub.device_address:#04x}")
                    hub.disconnect()
                    continue
                if device_address is not None:
                    logger.info(f"Found device with address {device_address:#04x} on port {port_name}")
                return hub
            except (SmartUSBHubError, serial.SerialException) as e:
                logger.warning(f"Failed to connect to {port_name}: {e}")
                continue

        if device_address is not None:
            logger.warning(f"No Smart USB Hub found with address {device_address:#04x}, "
                           f"or all devices are already connected.")
        else:
            logger.warning("No Smart USB Hub found, or all devices are already connected.")
        return None

    @classmethod
    def scan_and_connect_by_address(cls, device_address):
        """
        Connect to a Smart USB Hub by device address.

        .. warning::

           Addresses default to 0, so multiple devices may share one address, making this selection unreliable. Use ``SmartUSBHub(port)`` to select a serial port, or assign distinct addresses first.

        :param device_address: Device address to match (0x0000 - 0xFFFF).

        :returns: A connected SmartUSBHub instance, or None if no match was found.
        """
        _warn_legacy_api('scan_and_connect_by_address()', 'scan_and_connect(device_address=...)')
        return cls.scan_and_connect(device_address=device_address)

    @classmethod
    def auto_connect(cls, exclude_ports=None, feature_filter=None):
        """
        Scan and connect to the first available device, skipping busy ones.

        Busy or failing ports are skipped, as in :meth:`scan_and_connect`.

        :param exclude_ports: Set of ports to skip; defaults to ports already connected.

        :param feature_filter: If given, only connect to a device supporting this feature (see ``_check_feature_support`` for valid names).

        :returns: A connected SmartUSBHub instance, or None if none is available.
        """
        if exclude_ports is None:
            exclude_ports = cls._connected_ports.copy()

        ports = cls.scan_available_ports()
        if not ports:
            logger.warning("No Smart USB Hub devices found")
            return None

        logger.info(f"Found {len(ports)} device(s): {ports}")
        for port in ports:
            if port in exclude_ports:
                logger.debug(f"Skipping already connected port {port}")
                continue

            logger.info(f"Trying to connect to {port}...")
            try:
                hub = cls(port)
            except PortBusyError:
                logger.info(f"Port {port} is already in use, trying next device...")
                continue
            except (SmartUSBHubError, serial.SerialException) as e:
                logger.warning(f"Failed to connect to {port}: {e}, trying next device...")
                continue

            logger.info(f"Successfully connected to {port}")
            if feature_filter is not None and not hub._check_feature_support(feature_filter):
                logger.info(f"Device on {port} does not support '{feature_filter}', trying next device...")
                hub.disconnect()
                continue
            return hub

        logger.warning("All devices are unavailable (occupied or connection failed)")
        return None

    def is_connected(self):
        """
        Report whether the serial port is currently open.

        :returns: True if connected, False otherwise.
        """
        ser = getattr(self, 'ser', None)
        return bool(ser and ser.is_open)

    def disconnect(self):
        """
        Disconnect from the device and stop the receive thread.

        Idempotent and safe to call multiple times (e.g. via context-manager exit
        and atexit). Releases the process-local port registration and any held
        cross-process coordination lock.
        """
        # Claim cleanup once, including concurrent explicit and receive failures.
        # A closed instance must never release a later connection's port lock.
        with self._lifecycle_lock:
            if getattr(self, '_disconnect_started', False):
                return
            self._disconnect_started = True

        stop_event = getattr(self, 'stop_event', None)
        if stop_event is not None:
            stop_event.set()

        thread = getattr(self, 'uart_recv_thread', None)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1)

        ser = getattr(self, 'ser', None)
        if ser is not None and ser.is_open:
            try:
                ser.flush()
            except Exception:
                pass
            # Closing must still be attempted when flushing an unplugged serial
            # device raises.  Otherwise the OS handle can survive long enough to
            # make the immediate reconnect fail even after registry cleanup.
            try:
                ser.close()
            except Exception:
                pass
        self.ser = None
        if hasattr(self, "_v3_lock"):
            with self._v3_lock:
                self._v3_pending.clear()
                getattr(self, "_v3_async_deadlines", {}).clear()
                self._v3_header_len = V3_LEGACY_HEADER_LEN
                self._v3_protocol_known = False
                self._device_capabilities = None
                self._capabilities_checked = False
                self._capability_query_section = None
                self._capability_details_loaded.clear()

        with self._lifecycle_lock:
            SmartUSBHub._connected_ports.discard(self.port)
            SmartUSBHub._connected_addresses.pop(self.port, None)
            SmartUSBHub._instances.discard(self)
            self._release_port_lock(self.port)

    def close(self):
        """Close the connection. Alias for ``disconnect()``."""
        self.disconnect()

    def __enter__(self):
        """
        Enter the runtime context and return this instance.

        :returns: self
        """
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        """
        Exit the runtime context, disconnecting the device.

        :returns: False (exceptions are never suppressed).
        """
        self.disconnect()
        return False

    def _start(self):
        """
        Start the background receive thread.

        The daemon thread allows interpreter shutdown; ``disconnect`` and the
        atexit hook handle connection cleanup.
        """
        self.stop_event = threading.Event()
        self.uart_recv_thread = threading.Thread(
            target=self._uart_recv_task, name=f"{self.name}-rx", daemon=True)
        self.uart_recv_thread.start()

    def _sync_clock_on_connect(self):
        declaration = self._device_capabilities
        if not isinstance(declaration, _capabilities._DeviceCapabilityFields):
            return
        diagnostics = declaration.profile['diagnostics']
        if type(diagnostics.get('time_valid')) is not bool:
            return
        unix_s = int(time.time())
        if not 0 <= unix_s <= 0xFFFFFFFF:
            logger.warning("Host UTC is outside the device clock range")
            return
        event = self.ack_events[CMD_SET_UTC_TIME]
        self._send_v3_packet(CMD_SET_UTC_TIME, unix_s.to_bytes(4, 'little'))
        if event.wait(max(0.3, self.com_timeout)):
            diagnostics.update(time_valid=True, unix_time_s=unix_s)
        else:
            logger.warning("Device did not confirm UTC synchronization")

    @classmethod
    def _acquire_port_lock(cls, port):
        return _PortLock.acquire(port)

    @classmethod
    def _release_port_lock(cls, port):
        return _PortLock.release(port)

    @classmethod
    def _cleanup_all_instances(cls):
        """Disconnect every live instance. Registered with atexit for safe shutdown."""
        for instance in list(cls._instances):
            try:
                instance.disconnect()
            except Exception:
                pass

    @staticmethod
    def _encode_utf8_fit(text, max_bytes):
        data = str(text or "").strip().encode("utf-8")[:max_bytes]
        while True:
            try:
                data.decode("utf-8")
                return data
            except UnicodeDecodeError:
                data = data[:-1]

    @staticmethod
    def _encode_channel_name(name):
        return SmartUSBHub._encode_utf8_fit(name, 15)

    @staticmethod
    def _encode_device_alias(alias):
        return SmartUSBHub._encode_utf8_fit(alias, 15)

    # Callbacks, frame dispatch and command transport

    def register_disconnect_callback(self, callback):
        """Deprecated alias for register_callback("disconnect", callback)."""
        _warn_legacy_api('register_disconnect_callback()', 'register_callback("disconnect", callback)')
        return self.register_callback("disconnect", callback)

    def register_callback(self, cmd, callback):
        """Register a command callback or a host-side disconnect event.

        Command callbacks run on the receive thread with ``(channel, value)``;
        ``value`` is command-specific: an integer, list, or decoded dictionary.
        "disconnect" invokes a zero-argument callback on unexpected connection
        loss, after port cleanup, on the receive thread. Explicit disconnect()
        does not invoke it. Pass None to unregister either kind of callback.
        Each key has one callback; registering again replaces the previous one.
        """
        if cmd == "disconnect":
            if callback is not None and not callable(callback):
                raise TypeError("disconnect callback must be callable or None")
            self.disconnect_callback = callback
            return
        if cmd in self.callbacks:
            self.callbacks[cmd] = callback
            logger.info(f"Callback registered for command {cmd:#04x}")
        else:
            logger.warning(f"Invalid command {cmd:#04x}; cannot register callback.")

    def _invoke_callback(self, cmd, *args, **kwargs):
        """Invoke the registered callback; log its errors without stopping reception."""
        callback = self.callbacks.get(cmd)
        if callback:
            try:
                callback(*args, **kwargs)
            except Exception as e:
                logger.error(f"Error in callback for command {cmd:#04x}: {e}")

    def _cal_crc16(self, data):
        """Compute a CRC16 (poly 0x8005, init 0xFFFF). See ``_Codec.crc16``."""
        return _Codec.crc16(data)

    def _parse_protocol_frame(self, data):
        """
        Parse one frame from the front of a received byte buffer (V1/V2/V3).

        Thin wrapper over ``_Codec.parse_frame``; see there for the frame layouts
        and the return shape.
        """
        return _Codec.parse_frame(data, header_len=getattr(self, "_v3_header_len", V3_HEADER_LEN))

    def _uart_recv_task(self):
        """
        Background loop that reads the serial link and dispatches complete frames.

        Runs until ``stop_event`` is set or the serial link fails. On an unexpected
        disconnect the registered disconnect callback (if any) is invoked.
        """
        reader = _FrameReader(header_len=getattr(self, "_v3_header_len", V3_LEGACY_HEADER_LEN))
        while not self.stop_event.is_set():
            try:
                self._expire_async_v3_requests()
                reader.header_len = getattr(self, "_v3_header_len", V3_LEGACY_HEADER_LEN)
                incoming = b""
                if self.ser is not None and self.ser.in_waiting > 0:
                    incoming = self.ser.read(self.ser.in_waiting)
                for cmd, channel, value, length in reader.feed(incoming):
                    self._dispatch_frame(cmd, channel, value)
            except (OSError, AttributeError, serial.SerialException) as e:
                # ENXIO also occurs on an unexpected USB disappearance. Only
                # an explicit stop makes a receive failure expected.
                is_expected = self.stop_event.is_set()

                if is_expected:
                    logger.debug(f"UART disconnected (expected): {e}")
                else:
                    logger.error("Error reading from UART port=%s errno=%s: %s",
                                 self.port, getattr(e, "errno", None), e,
                                 exc_info=True)

                # A failed receive loop must perform the same lifecycle cleanup
                # as an explicit disconnect.  Merely dropping ``self.ser`` leaves
                # the process-local port registry and cross-process lock held, so
                # every later reconnect is rejected as busy until the process
                # exits.  Capture the callback first because disconnect is also
                # allowed to clear it in future implementations.
                disconnect_callback = self.disconnect_callback
                self.disconnect_callback = None
                self.disconnect()
                if not is_expected and disconnect_callback:
                    disconnect_callback()
                if not is_expected:
                    logger.error("UART disconnected")
                break
            time.sleep(self._rx_poll_interval)

    def _handle_protocol_format(self, channel, value):
        self._protocol_format_reply = (channel, value)

    def _negotiate_v3_protocol(self):
        if getattr(self, "_v3_protocol_known", False):
            return
        event = self.ack_events[CMD_GET_PROTOCOL_FORMAT]
        for _ in range(2):
            event.clear()
            self._protocol_format_reply = None
            self._send_packet(CMD_GET_PROTOCOL_FORMAT, None, 0)
            if event.wait(max(0.2, self.com_timeout)):
                if self._protocol_format_reply not in ((3, V3_HEADER_LEN), (255, 255)):
                    raise DeviceConnectionError("Unsupported V3 protocol format")
                self._v3_header_len = V3_HEADER_LEN if self._protocol_format_reply == (3, V3_HEADER_LEN) else V3_LEGACY_HEADER_LEN
                self._v3_protocol_known = True
                return
        # Legacy devices may silently ignore this read-only command.
        self._v3_protocol_known = True

    def _dispatch_frame(self, cmd, channel, value):
        if isinstance(value, dict) and "request_id" in value:
            with self._v3_lock:
                self._expire_async_v3_requests()
                if value["flags"] == V3_FLAG_REQUEST:
                    return
                if not value["stream"]:
                    pending = self._v3_pending.get(cmd)
                    # Serial bodies solicited by a V1 query have no request ID.
                    v1_serial = (cmd == CMD_GET_SERIAL_NO and value["request_id"] == 0
                                 and pending is None)
                    if not v1_serial and pending != value["request_id"]:
                        logger.debug("Discarding unmatched V3 response cmd=%02X id=%s", cmd, value["request_id"])
                        return
                    if not v1_serial:
                        self._cancel_v3_request(cmd, pending)
                    self._last_v3_status[cmd] = value["status"]
                    if value["status"] != V3_STATUS_OK:
                        self.last_protocol_error = {"cmd": cmd, "request_id": value["request_id"],
                                                    "status": value["status"]}
                        self._last_v3_status[cmd] = value["status"]
                        event = self.ack_events.get(cmd)
                        if event is not None:
                            event.protocol_status = value["status"]
                            event.set()
                        # Deliver diagnostics to callback-only consumers (e.g. board
                        # temperature), while keeping success caches untouched.
                        self._invoke_callback(cmd, channel, value)
                        return
                    self.last_protocol_error = None
                self._dispatch_frame_impl(cmd, channel, value)
        else:
            self._dispatch_frame_impl(cmd, channel, value)

    # Frame handlers update cached state or response validity. The dispatcher
    # invokes callbacks and signals ACK events for command replies.

    def _dispatch_frame_impl(self, cmd, channel, value):
        """
        Route one decoded frame to its state handler and ACK / wake sinks.

        This is the seam between the transport (read + frame the bytes) and the
        session (update state, satisfy waiters). Called only from the receive
        thread, one call per complete frame.
        """
        # Persistent V1/V2 setters retain their success frames. Firmware uses
        # out-of-domain values to report a failed save; such replies acknowledge
        # receipt without claiming that the configuration was stored.
        if cmd in (CMD_SET_OPERATE_MODE, CMD_SET_BUTTON_CONTROL, CMD_SET_AUTO_RESTORE):
            self.ack_events[cmd].response_ok = channel == 0 and value in (0, 1)
        elif cmd in (CMD_SET_DEFAULT_POWER_STATUS, CMD_SET_DEFAULT_DATALINE_STATUS):
            self.ack_events[cmd].response_ok = (isinstance(value, list) and len(value) == 2
                                                 and all(v in (0, 1) for v in value))
        elif cmd == CMD_FACTORY_RESET:
            self.ack_events[cmd].response_ok = channel == 0 and value == 0
        if cmd in (CMD_SET_CHANNEL_KEEP_CONNECTION, CMD_SET_CHANNEL_MAIN_POWER):
            self.ack_events[cmd].response_ok = channel != 0xff and value == 1
        elif cmd == CMD_GET_CHANNEL_CHARGE_MODE and channel in (1, 2, 4, 8):
            self.channel_charge_modes[channel.bit_length()] = value
        if cmd in self._STATUS_MASK_QUERIES:
            if not self._handle_channel_status_mask(cmd, channel, value):
                return
        if cmd in self._DEFAULT_MASK_QUERIES:
            if not self._handle_default_status_mask(cmd, channel, value):
                return
        handler = self._frame_handlers.get(cmd)
        if handler is not None:
            if cmd in (CMD_ALERT_CONFIG, CMD_GET_ALERT_STATUS, CMD_CLEAR_ALERT_LATCH, CMD_ALERT_EVENT_SUBSCRIPTION, CMD_RESET_PROTECTION_TRIP) and isinstance(value, dict):
                value = dict(value, _alert_cmd=cmd)
            handler(channel, value)

        # Stream frames are unsolicited notifications and must not satisfy a
        # pending ACK wait.
        is_stream_notify = (isinstance(value, dict)
                            and value.get("v3") and value.get("stream"))
        if cmd == CMD_DEBUG_LOG and is_stream_notify:
            self._invoke_callback(cmd, channel, value)
        if cmd in self.ack_events and not is_stream_notify:
            self._invoke_callback(cmd, channel, value)
            self.ack_events[cmd].set()

        # Wake anyone waiting for content-based completion (see
        # _wait_for_channel_cache); cheap and unconditional.
        with self._frame_condition:
            self._frame_condition.notify_all()

    def _convert_channel(self, channel_mask):
        """
        Convert a channel bitmask into a list of 1-based channel numbers.

        :param channel_mask: Bitmask (bit0 = channel 1, bit1 = channel 2, ...).

        :returns: List of channel numbers present in the mask.
        """
        channels = []
        ch = 1
        while channel_mask:
            if channel_mask & 0x01:
                channels.append(ch)
            channel_mask >>= 1
            ch += 1
        return channels

    def _send_packet(self, cmd, channels, data=None):
        """
        Build and send a V1/V2 packet to the device.

        Serializes writes and applies the configured minimum write interval and
        post-write settle delay, independently of ``ENABLE_SYNC_LOCK``.

        :param cmd: Command byte.

        :param channels: Channel list, or the raw address high byte for CMD_SET_DEVICE_ADDRESS.

        :param data: Extra payload byte(s); defaults to a single 0x00 byte.

        :returns: The bytearray that was written.
        """
        if cmd == CMD_SET_DEVICE_ADDRESS:
            channel_mask = channels
        elif channels is None:
            channel_mask = 0
        else:
            channel_mask = self._channel_mask(channels)

        if data is None:
            data = [0x00]
        elif not isinstance(data, list):
            data = [data]

        packet = _Codec.encode_v1v2(cmd, channel_mask, data)

        with self._send_lock:
            elapsed = time.time() - self._last_send_time
            if elapsed < self._min_send_interval:
                time.sleep(self._min_send_interval - elapsed)
            if self.ser and self.ser.is_open:
                self.ser.write(packet)
            self._last_send_time = time.time()
            time.sleep(self._mcu_response_wait)
            logger.debug(f"Sent command: {packet.hex()}")
        return packet

    def _cancel_v3_request(self, cmd, request_id):
        with self._v3_lock:
            if self._v3_pending.get(cmd) == request_id:
                self._v3_pending.pop(cmd, None)
                getattr(self, "_v3_async_deadlines", {}).pop(cmd, None)

    def _track_async_v3_request(self, cmd):
        """Retire fire-and-forget requests even when nobody calls Event.wait()."""
        if getattr(self, "_v3_header_len", V3_LEGACY_HEADER_LEN) != V3_HEADER_LEN:
            return
        with self._v3_lock:
            request_id = self._v3_pending.get(cmd)
            if request_id is not None:
                self._v3_async_deadlines[cmd] = (request_id, time.monotonic() + self.com_timeout)

    def _expire_async_v3_requests(self):
        deadlines = getattr(self, "_v3_async_deadlines", {})
        if not deadlines:
            return
        with self._v3_lock:
            now = time.monotonic()
            for cmd, (request_id, deadline) in list(deadlines.items()):
                if now >= deadline:
                    self._cancel_v3_request(cmd, request_id)
                    deadlines.pop(cmd, None)

    def _send_v3_packet(self, cmd, payload=b""):
        """
        Build and send a V3 packet to the device.

        :param cmd: Command byte.

        :param payload: Payload as bytes, bytearray, list of ints, or a single int.

        :returns: The bytearray that was written.

        :raises ValueError: If the payload exceeds ``V3_MAX_DATA_LEN.``
        """
        header_len = getattr(self, "_v3_header_len", V3_LEGACY_HEADER_LEN)
        request_id = 1
        if header_len == V3_HEADER_LEN:
            with self._v3_lock:
                self._expire_async_v3_requests()
                # Callback-only diagnostic polls may replace a lost earlier poll.
                if (cmd in self._v3_pending and cmd in self.ack_events and
                        cmd not in (CMD_GET_DEBUG_TEMPERATURE, CMD_SET_DEBUG_LOG_ENABLE)):
                    raise SmartUSBHubError(f"V3 command 0x{cmd:02X} is already awaiting a response")
                now = time.monotonic()
                if not hasattr(self, "_v3_recent_order"):
                    self._v3_recent_order = deque()
                while self._v3_recent_order and now - self._v3_recent_order[0][1] >= 60:
                    expired_id, _ = self._v3_recent_order.popleft()
                    self._v3_recent_ids.pop(expired_id, None)
                active = set(self._v3_pending.values())
                for _ in range(65535):
                    request_id = self._v3_next_id
                    self._v3_next_id = request_id % 65535 + 1
                    if request_id not in active and request_id not in self._v3_recent_ids:
                        break
                else:
                    raise SmartUSBHubError("V3 request IDs temporarily exhausted")
                # Encode before publication so invalid arguments leave no pending request.
                packet = _Codec.encode_v3(cmd, payload, request_id=request_id)
                self._v3_pending[cmd] = request_id
                self._v3_recent_ids[request_id] = now
                self._v3_recent_order.append((request_id, now))
                self.last_protocol_error = None
                event = self.ack_events.get(cmd)
                if event is not None:
                    event.clear()
                    event.on_timeout = lambda: self._cancel_v3_request(cmd, request_id)
        else:
            packet = _Codec.encode_v3(cmd, payload, header_len=header_len)
        if cmd == CMD_GET_CHANNEL_MEASUREMENTS:
            event = self.ack_events.get(cmd)
            if event is not None:
                flags = packet[header_len + 1] if len(packet) == header_len + 2 else 0
                event.measurement_control_ack = {
                    V3_MEAS_FLAG_STREAM_ENABLE: b"\x01",
                    V3_MEAS_FLAG_STREAM_DISABLE: b"\x00",
                }.get(flags)
        try:
            with self._send_lock:
                elapsed = time.time() - self._last_send_time
                if elapsed < self._min_send_interval:
                    time.sleep(self._min_send_interval - elapsed)
                if self.ser and self.ser.is_open:
                    written = self.ser.write(packet)
                    if written != len(packet):
                        raise DeviceConnectionError("Incomplete V3 serial write")
                self._last_send_time = time.time()
                time.sleep(self._mcu_response_wait)
        except Exception:
            if header_len == V3_HEADER_LEN:
                with self._v3_lock:
                    if self._v3_pending.get(cmd) == request_id:
                        self._v3_pending.pop(cmd, None)
            raise
        return packet

    def _wait_for_ack_with_recovery(self, cmd, timeout=None):
        """
        Wait for a command ACK, triggering MCU recovery after repeated failures.

        The caller must clear ``self.ack_events[cmd]`` immediately before sending
        the command (the same discipline the get_* methods follow). This wait then
        consumes exactly that command's ACK and clears the event again on success,
        so a satisfied ACK is consumed before the next wait. Current V3 also
        matches request IDs and retires timed-out requests; clearing an Event
        alone cannot distinguish late replies on legacy V1/V2 or non-current framing.

        :param cmd: Command code to wait on.

        :param timeout: Wait timeout in seconds; defaults to ``self.com_timeout``.

        :returns: True on an accepted ACK, False on rejection or timeout.
        """
        if timeout is None:
            timeout = self.com_timeout

            if (cmd in (CMD_SET_CHANNEL_KEEP_CONNECTION, CMD_SET_CHANNEL_MAIN_POWER,
                        CMD_SET_CHANNEL_POWER, CMD_SET_CHANNEL_POWER_INTERLOCK)
                    and getattr(self, 'product_type', None) == 4 and getattr(self, 'revision', None) == 2):
                # Four consecutive VBUS discharge intervals are possible on RevC.
                timeout = max(timeout, 4.0)

        ack_event = self.ack_events.get(cmd)
        if not ack_event:
            return False

        # The event was cleared before the send, so a set flag means this command's
        # ACK arrived (possibly between the send and this wait, in which case wait()
        # returns at once). Clear it again so the next reuse starts clean.
        if ack_event.wait(timeout):
            ack_event.clear()
            self._consecutive_failures = 0
            return True

        if (getattr(ack_event, "protocol_status", V3_STATUS_OK) != V3_STATUS_OK
                or not getattr(ack_event, "response_ok", True)):
            return False
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._max_consecutive_failures:
            logger.warning(f"Too many consecutive failures ({self._consecutive_failures}); "
                           f"triggering MCU recovery...")
            self._trigger_mcu_recovery()
            self._consecutive_failures = 0
        return False

    def _trigger_mcu_recovery(self):
        """Give the MCU state machine time to recover and flush stale input."""
        logger.debug("Triggering MCU state-machine recovery...")
        time.sleep(0.15)  # Allow the MCU parser to time out a partial command.
        if self.ser and self.ser.is_open:
            try:
                if self.ser.in_waiting > 0:
                    self.ser.reset_input_buffer()
                    logger.debug("Cleared input buffer during recovery")
            except Exception as e:
                logger.warning(f"Failed to clear input buffer: {e}")


# Disconnect every open instance on interpreter exit as a safety net for callers
# that forget to disconnect() or use the context-manager form.
atexit.register(SmartUSBHub._cleanup_all_instances)
