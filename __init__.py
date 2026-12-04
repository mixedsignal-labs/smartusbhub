# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Compatibility imports for callers using the repository root as a package."""

if __package__:
    from .smartusbhub import *
    from .smartusbhub import __version__
else:
    from smartusbhub import *
    from smartusbhub import __version__


__all__ = [
    '__version__',
    'SmartUSBHub',
    'SmartUSBHubError',
    'PortBusyError',
    'PortPermissionError',
    'DeviceConnectionError',
    'FeatureNotSupportedError',
    'FirmwareUpdateRecommendedWarning',
    'PRODUCT_TYPE_TABLE',
    'OPERATE_MODE_NORMAL', 'OPERATE_MODE_INTERLOCK',
]
