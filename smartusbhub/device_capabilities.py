# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Device capability declarations, their source and protocol version."""

import copy

from . import _capability_decoder as _capabilities
from . import logger
from ._command_lock import synchronized
from ._product_catalog import _LEGACY_PRODUCT_CAPABILITIES
from ._device_protocol import (
    CMD_GET_CAPABILITIES, V3_HEADER_LEN, V3_LEGACY_HEADER_LEN, V3_STATUS_UNSUPPORTED_COMMAND,
    V3_STATUS_UNSUPPORTED_FEATURE,
)
from .errors import FeatureNotSupportedError


class _DeviceCapabilities:
    """Device capability declarations, their source and protocol version."""

    _decode_capability_payload = staticmethod(_capabilities._decode_binary_capabilities)

    # Device capabilities and protocol version

    @property
    def capabilities_source(self):
        """device / legacy / unavailable; capability absence is never support."""
        if getattr(self, "_device_capabilities", None) is not None:
            return "device"
        if getattr(self, "_v3_header_len", V3_LEGACY_HEADER_LEN) == V3_HEADER_LEN:
            return "unavailable"
        return "legacy"

    @synchronized
    def get_capability(self, refresh=False):
        """Return the decoded MCU capability document with advertised details merged.

        Factory provisioning data, including the signed identity slot, is omitted.

        No legacy/model-derived flags are added. None means no MCU declaration.
        refresh=True requests the summary and known advertised sections again.
        :param bool refresh: Query the declaration again.
        :returns: Independent MCU declaration, or None.
        :rtype: dict or None
        """
        previous = getattr(self, "_device_capabilities", None)
        if refresh:
            self._capability_summary_invalid = False
            self._device_capabilities = None
            self._capabilities_checked = False
        self._query_device_capabilities()
        document = getattr(self, "_device_capabilities", None)
        if document is None and refresh and not self._capability_summary_invalid:
            self._device_capabilities = previous
        if isinstance(document, _capabilities._DeviceCapabilityFields):
            return copy.deepcopy(document.profile)
        return copy.deepcopy(document)

    def _control_fields(self):
        """Return SDK control fields from one independent capability snapshot."""
        document = self.get_capability()
        if isinstance(document, dict) and isinstance(document.get('protocol'), dict):
            if document['protocol'].get('capability_schema') == 2:
                return dict(_capabilities._DeviceCapabilityFields(document))
        return document

    def get_protocol_info(self):
        """Return the protocol API version and its source.

        Only known pre-declaration devices receive the SDK legacy baseline.
        Missing/invalid versions on current devices stay unknown.
        :returns: Protocol version and source. Legacy recommendation fields are inactive.
        :rtype: dict
        """
        document = getattr(self, "_device_capabilities", None) or {}
        declaration = document.get("protocol", {})
        value = declaration.get("version") if isinstance(declaration, dict) else None
        parts = value.split(".") if isinstance(value, str) else []
        valid = (len(parts) == 3 and all(p.isascii() and p.isdigit() and
                 (p == "0" or not p.startswith("0")) for p in parts))
        if valid:
            version, source = value, "device"
        elif self.capabilities_source == "legacy" and getattr(self, "product_type", None) in _LEGACY_PRODUCT_CAPABILITIES:
            version, source = "1.0.0", "legacy"
        else:
            version, source = None, "unavailable"
        return dict(version=version, source=source, recommended_version=None,
                    update_recommended=False, message="")

    def _check_feature_support(self, feature_name):
        """Use device declarations; infer only for legacy firmware."""
        capability_name = _capabilities._FEATURE_CAPABILITY.get(feature_name)
        if capability_name is None:
            raise FeatureNotSupportedError(f"Unknown feature name: {feature_name}")
        # Streaming calls this for each sample. Read just the requested flag
        # from the current snapshot instead of copying the compatibility view.
        remote = getattr(self, "_device_capabilities", None)
        if remote is not None:
            return _capabilities._profile_group(remote.get(capability_name)).get("supported") is True
        if self.capabilities_source == "legacy":
            if self.product_type is None:
                self.product_type = self.get_product_type()
            if self.product_type not in _LEGACY_PRODUCT_CAPABILITIES:
                raise FeatureNotSupportedError(f"Unknown product type: {self.product_type!r}")
            return self._get_capabilities()[capability_name].get("supported") is True
        return False

    def _legacy_capabilities(self):
        """The sole product/version-based capability adapter."""
        row = _LEGACY_PRODUCT_CAPABILITIES.get(self.product_type, {})
        major = getattr(self, "firmware_version_major", None)
        modern = isinstance(major, int) and major >= 2
        capabilities = {}
        fields = {"measurement": "enable_adc", "usb2_data_switch": "enable_usb2_data_switch",
                  "usb3_data_switch": "enable_usb3_data_switch", "overcurrent": "enable_overcurrent",
                  "upstream_host_switch": "enable_upstream_host_switch",
                  "current_limit_switch": "enable_ilim_switch"}
        for name, field in fields.items():
            supported = bool(row.get(field, False))
            controllable = supported
            if name == "upstream_host_switch":
                controllable = supported and isinstance(major, int) and major >= 3
            elif name == "current_limit_switch":
                controllable = False
            capabilities[name] = dict(supported=supported, controllable=controllable)
        capabilities["measurement"]["stream"] = modern and capabilities["measurement"]["supported"] and not self._uses_legacy_measurement_queries()
        version = (major or 0, getattr(self, "firmware_version_minor", 0) or 0)
        batch = self.product_type == 0x04 and version >= (3, 13)
        capabilities["measurement"]["capture"] = batch
        capabilities["measurement"]["sample_rates"] = ([10, 100, 500] if version >= (3, 14) else [500]) if batch else []
        capabilities["measurement"]["filters"] = ["instant", "avg8"] if batch else []
        for name in ("power", "auto_restore", "interlock"):
            capabilities[name] = dict(supported=True, controllable=True)
        for name in ("identify", "device_alias", "channel_names"):
            capabilities[name] = dict(supported=modern, controllable=modern)
        # Legacy firmware does not declare these. UI may use a legacy probe.
        for name in ("board_temperature", "button_control", "authentication", "debug_log"):
            capabilities[name] = dict(supported=None, controllable=False)
        capabilities["board_temperature"]["readable"] = None
        return capabilities

    def _get_capabilities(self):
        """Return cached capability declarations or the legacy compatibility view.

        Missing fields on a declaring device remain unknown (supported=None),
        never backfilled from its model. Returned values are independent copies.
        :returns: Capability entries with supported and controllable fields.
        :rtype: dict
        """
        if self.capabilities_source == "legacy":
            return self._legacy_capabilities()
        remote = getattr(self, "_device_capabilities", None) or {}
        capabilities = {}
        for name in set(_capabilities._CAPABILITY_NAMES) | (set(remote) - {"schema", "channels", "detail_groups", "section", "model", "protocol", "type", "subtype"}):
            value = remote.get(name)
            if type(value) is bool:
                capabilities[name] = dict(supported=value, controllable=value and name in _capabilities._CAPABILITY_NAMES)
            elif isinstance(value, dict) and type(value.get("supported")) is bool:
                capabilities[name] = copy.deepcopy(value)
                capabilities[name].setdefault("controllable", False)
                if name not in _capabilities._CAPABILITY_NAMES:
                    capabilities[name]["controllable"] = False
            else:
                capabilities[name] = dict(supported=None, controllable=False)
        # These capabilities have no public SDK configuration method.
        for name in ("board_temperature", "current_limit_switch"):
            capabilities[name]["controllable"] = False
        if isinstance(remote.get("protocol"), dict):
            capabilities["protocol"] = copy.deepcopy(remote["protocol"])
        return capabilities

    def _accept_capability_fragment(self, packet, section):
        if section is None:
            profile = packet
            for group in ('identity', 'protocol', 'capabilities', 'specifications', 'factory_defaults', 'diagnostics', 'options'):
                if not isinstance(profile.get(group), dict):
                    return
            count = profile['specifications'].get('channel_count')
            advertised = profile['protocol'].get('advertised_detail_groups')
            if type(count) is not int or not 1 <= count <= 16 or not isinstance(advertised, list):
                return
            if not all(isinstance(name, str) for name in advertised):
                return
            # Temperature is optional; keep the rest of a valid declaration.
            required_groups = ['measurement', 'alerts']
            if 'system_temperature' in profile['capabilities']:
                required_groups.append('system_temperature')
            for key in required_groups:
                if type(_capabilities._profile_group(profile['capabilities'].get(key)).get('supported')) is not bool:
                    return
            if type(profile['capabilities'].get('authentication')) is not bool:
                return
            self._device_capabilities = _capabilities._DeviceCapabilityFields(profile)
            self._capability_details_loaded = set()
            return
        current = self._device_capabilities
        if not isinstance(current, _capabilities._DeviceCapabilityFields) or section not in _capabilities._CAP_DETAIL_ORDER:
            return
        # The local section template controls the keys decoded from the wire.
        fragment = {key: value for key, value in packet.items() if key != 'section'}
        profile = copy.deepcopy(current.profile)
        _capabilities._merge_profile(profile, fragment)
        self._device_capabilities = _capabilities._DeviceCapabilityFields(profile)
        self._capability_details_loaded.add(section)

    def _handle_capabilities(self, channel, value):
        if not isinstance(value, dict) or not value.get("v3"):
            return
        try:
            payload = value["payload"]
            data = self._decode_capability_payload(payload)
            section = data.get("section")
            if section != getattr(self, "_capability_query_section", None):
                return
            family = payload[len(_capabilities._CAP_SIGNATURE) + 1]
            if section is not None and family != getattr(self, "_capability_family", None):
                return
            self._accept_capability_fragment(data, section)
            if section is None:
                self._capability_family = family
        except (KeyError, AttributeError, ValueError, TypeError) as error:
            if getattr(self, "_capability_query_section", None) is None:
                self._capability_summary_invalid = True
            logger.warning("Invalid device capability payload: %s", error)

    def _query_device_capabilities(self):
        if getattr(self, "_capabilities_checked", False):
            return
        if getattr(self, "_v3_header_len", V3_LEGACY_HEADER_LEN) != V3_HEADER_LEN:
            self._capabilities_checked = True
            return
        event = self.ack_events[CMD_GET_CAPABILITIES]
        def query(section=None):
            self._capability_query_section = section
            try:
                for _ in range(2):
                    event.clear()
                    selector = bytes([_capabilities._CAP_SECTIONS[section]]) if section else b""
                    self._send_v3_packet(CMD_GET_CAPABILITIES, selector)
                    if event.wait(max(0.3, self.com_timeout)):
                        if section is None and self._device_capabilities is not None:
                            return
                        if section in self._capability_details_loaded:
                            return
                    if event.protocol_status in (V3_STATUS_UNSUPPORTED_COMMAND, V3_STATUS_UNSUPPORTED_FEATURE):
                        return
            finally:
                self._capability_query_section = None
        query()
        if self._device_capabilities is not None:
            for section in dict.fromkeys(self._device_capabilities.get("detail_groups", [])):
                variants = _capabilities._CAP_PROFILES[section]
                if "both" in variants or _capabilities._CAP_FAMILY_NAMES.get(self._capability_family) in variants:
                    query(section)
        self._capabilities_checked = True
