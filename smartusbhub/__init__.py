# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Control SmartUSBHub devices through the USB CDC command port.

See README.md for usage and docs/protocol.md for frame formats and commands.
"""

import logging as _logging
import sys as _sys

logger = _logging.getLogger(__name__)
logger.addHandler(_logging.NullHandler())

__version__ = "1.4.1"

# Applications may disable the per-instance command lock for concurrency tests.
ENABLE_SYNC_LOCK = True

from . import _capability_decoder, hub_connection
from ._capability_decoder import (
    _ALERT_SUPPORT, _ALERT_TYPE_CODES, _ALERT_TYPE_NAMES, _CAPABILITY_NAMES,
    _CAP_DETAIL_ORDER, _CAP_ENUMS, _CAP_FAMILIES, _CAP_FAMILY_NAMES, _CAP_FIELDS,
    _CAP_FIELD_TYPES, _CAP_PROFILES, _CAP_SECTIONS, _CAP_SECTION_NAMES, _CAP_SIGNATURE,
    _CHANNEL_SUPPORT, _DEFAULT_SUPPORT, _DEVICE_SUPPORT, _DeviceCapabilityFields,
    _FEATURE_CAPABILITY, _MANAGEMENT_SUPPORT, _MEASUREMENT_FILTER_NAMES, _MEASUREMENT_SUPPORT,
    _decode_binary_capabilities, _merge_profile,
    _profile_fields, _profile_group, _unpack_fields,
)
from ._product_catalog import _LEGACY_PRODUCT_CAPABILITIES
from ._device_protocol import _Codec, _CommandEvent, _FrameReader
from .errors import _warn_legacy_api
from .hub_connection import *
from .hub_connection import _PortLock

# Earlier source checkouts exposed these module paths to tools and serialized objects.
hub = hub_connection
_capabilities = _capability_decoder
_sys.modules[__name__ + ".hub"] = hub_connection
_sys.modules[__name__ + "._capabilities"] = _capability_decoder

__all__ = [name for name in vars(hub_connection) if not name.startswith("_")]
__all__.append("ENABLE_SYNC_LOCK")
