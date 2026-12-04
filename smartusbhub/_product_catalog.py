# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Product display metadata and capabilities for legacy firmware."""

# Product identity/display metadata. New products need no capability entry here.
PRODUCT_CATALOG = {
    0x00: {
        "name": "HBP_USB2_4CH",
        "channels": 4,
        "description": "USB2.0 4-channel hub"
    },
    0x01: {
        "name": "HBL_USB2_2CH",
        "channels": 2,
        "description": "USB2.0 2-channel hub"
    },
    0x02: {
        "name": "HBP_USB2_7CH",
        "channels": 7,
        "description": "USB2.0 7-channel hub"
    },
    0x03: {
        "name": "HBP_USB2_7CH_ADC",
        "channels": 7,
        "description": "USB2.0 7-channel hub with multichannel measurement unit voltage/current monitoring"
    },
    0x04: {
        "name": "HBP_USB3_4CH",
        "channels": 4,
        "description": "USB3.0 4-channel RevB hub with hardware measurement unit monitoring and dual-host selection"
    },
    0x05: {
        "name": "HBL_USB2_4CH",
        "channels": 4,
        "description": "USB2.0 4-channel power-control hub"
    }
}

# Frozen compatibility knowledge for firmware that cannot declare capabilities.
# Do not add new products/features here; implement GET_CAPABILITIES in firmware.
_LEGACY_PRODUCT_CAPABILITIES = {
    0x00: {
        "enable_adc": True,
        "enable_usb2_data_switch": True,
        "enable_usb3_data_switch": False,
        "enable_ilim_switch": False,
        "ack_timeout": 0.1
    },
    0x01: {
        "enable_adc": False,
        "enable_usb2_data_switch": False,
        "enable_usb3_data_switch": False,
        "enable_ilim_switch": False,
        "ack_timeout": 0.1
    },
    # Legacy standard 7CH firmware used 0x03 only after detecting all multichannel measurement units.
    0x02: {
        "enable_adc": False,
        "enable_usb2_data_switch": True,
        "enable_usb3_data_switch": False,
        "enable_ilim_switch": False,
        "enable_overcurrent": True,
        "ack_timeout": 0.1
    },
    0x03: {
        "enable_adc": True,
        "enable_usb2_data_switch": True,
        "enable_usb3_data_switch": False,
        "enable_ilim_switch": False,
        "enable_overcurrent": True,
        "ack_timeout": 0.1
    },
    # Historical measurement hardware/capture traffic needs more control-response headroom.
    0x04: {
        "enable_upstream_host_switch": True,
        "enable_adc": True,
        "enable_usb2_data_switch": True,
        "enable_usb3_data_switch": True,
        "enable_ilim_switch": False,
        "ack_timeout": 0.5
    },
    0x05: {
        "enable_adc": False,
        "enable_usb2_data_switch": False,
        "enable_usb3_data_switch": False,
        "enable_ilim_switch": False,
        "enable_overcurrent": False,
        "ack_timeout": 0.1
    }
}

# Backward-compatible public view for older callers of get_product_info().
# Connected-device feature decisions never read enable_* from this merged view.
PRODUCT_TYPE_TABLE = {
    key: dict(info, **_LEGACY_PRODUCT_CAPABILITIES.get(key, {}))
    for key, info in PRODUCT_CATALOG.items()
}
