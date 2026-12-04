# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""SDK exceptions and published API migration warnings."""

import warnings


class LegacyAPIWarning(FutureWarning):
    """Visible migration notice for a supported, previously published API."""


def _warn_legacy_api(name, replacement):
    warnings.warn(f"{name} is a legacy API. Migrate to {replacement}.",
                  LegacyAPIWarning, stacklevel=3)


class FirmwareUpdateRecommendedWarning(UserWarning):
    """Compatibility type for the former firmware update warning."""


class SmartUSBHubError(Exception):
    """
    Base class for all errors raised by this library.

    Catch this to handle any SmartUSBHub-specific failure regardless of subtype.
    """
    pass


class PortBusyError(SmartUSBHubError, ValueError):
    """
    Raised when a serial port is already in use by another instance or process.

    Also subclasses ``ValueError`` for backward compatibility with callers that
    previously caught the ``ValueError`` raised on a busy port.
    """
    pass


class PortPermissionError(SmartUSBHubError, PermissionError):
    """
    Raised when the operating system denies access to a serial port.

    Kept distinct from :class:`PortBusyError` so command-line applications can
    provide an actionable permissions hint instead of incorrectly reporting
    that another process owns the port.
    """
    pass


class DeviceConnectionError(SmartUSBHubError):
    """
    Raised when a device does not respond during connection setup.

    Typically means the port is not a SmartUSBHub or the device is unresponsive.
    """
    pass


class FeatureNotSupportedError(SmartUSBHubError, ValueError):
    """
    Raised when a requested feature is not supported by the connected product model.

    Also subclasses ``ValueError`` for backward compatibility.
    """
    pass
