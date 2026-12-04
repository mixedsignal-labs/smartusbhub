# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Decode and normalize device capability profiles without device I/O."""

import copy
import json
from pkgutil import get_data


# Load the bundled wire registry once, independent of the current directory.
_registry = json.loads(get_data(__package__, "capabilities-v1.json"))
_CAP_SIGNATURE = bytes.fromhex(_registry["wire_id"])
_CAP_DETAIL_ORDER = tuple(_registry["detail_order"])
_CAP_SECTIONS = _registry["sections"]
_CAP_FIELDS = _registry["fields"]
_CAP_FAMILIES = _registry["families"]
_CAP_ENUMS = _registry["enums"]
_CAP_PROFILES = _registry["profiles"]
_CAP_FIELD_TYPES = {field["id"]: (name, field["type"]) for name, field in _CAP_FIELDS.items()}
_CAP_FAMILY_NAMES = {v: k for k, v in _CAP_FAMILIES.items()}
_CAP_SECTION_NAMES = {number: name for name, number in _CAP_SECTIONS.items()}


def _decode_binary_capabilities(payload, additional_decoders=None, *, field_types=_CAP_FIELD_TYPES,
                                profiles=_CAP_PROFILES, section_names=_CAP_SECTION_NAMES):
    """Decode the stable V1 envelope and expand the recognized TLV fields."""
    start = len(_CAP_SIGNATURE)
    if len(payload) < start + 2 or payload[:start] != _CAP_SIGNATURE:
        raise ValueError("unrecognized capability profile signature")
    section = section_names[payload[start]]
    profile = _CAP_FAMILY_NAMES.get(payload[start + 1])
    variants = profiles[section]
    template = variants["both"] if "both" in variants else variants[profile]
    values = {}
    pos = start + 2
    while pos < len(payload):
        if len(payload) - pos < 2:
            raise ValueError("truncated capability field header")
        tag, size = payload[pos:pos + 2]
        pos += 2
        if size > len(payload) - pos:
            raise ValueError("truncated capability field")
        data = payload[pos:pos + size]
        pos += size
        if tag == 0:
            if size < 2:
                raise ValueError("truncated extended capability ID")
            tag = int.from_bytes(data[:2], "little")
            if tag < 256:
                raise ValueError("noncanonical extended capability ID")
            data = data[2:]
            size -= 2
        if tag not in field_types:
            continue
        name, kind = field_types[tag]
        if name in values:
            raise ValueError("duplicate capability field")
        if kind == "text":
            value = data.decode("utf-8")
        elif kind in ("bool", "nullable_bool", "alerts", "rates", "host_ids") and data in (b"\x00", b"\x01"):
            value = bool(data[0])
            if kind in _CAP_ENUMS:
                value = copy.deepcopy(_CAP_ENUMS[kind][data[0]])
        elif kind in ("nullable_u32", "nullable_bool", "levels") and size == 0:
            value = None
        elif kind == "indicators" and size % 3 == 0:
            roles = {1: "system", 2: "channel", 3: "host"}
            colors = ((1, "red"), (2, "green"), (4, "blue"), (8, "white"))
            value = []
            seen = set()
            for offset in range(0, size, 3):
                role, index, mask = data[offset:offset + 3]
                if (role not in roles or (role == 1) != (index == 0)
                        or (role, index) in seen or mask not in (1, 2, 4, 7, 8)):
                    raise ValueError("invalid indicator description")
                seen.add((role, index))
                value.append({"role": roles[role], "index": index,
                              "type": "rgb" if mask == 7 else "single_color",
                              "colors": [name for bit, name in colors if mask & bit]})
        elif additional_decoders and kind in additional_decoders:
            value = additional_decoders[kind](data)
        elif kind == "filter_modes" and size == 3:
            mask = int.from_bytes(data[:2], "little")
            default = data[2]
            if default >= 16 or not mask & (1 << default):
                raise ValueError("default measurement filter is not enabled")
            value = [row.copy() for row in _CAP_ENUMS["filter_modes"] if mask & (1 << row["id"])]
            values["filter_default"] = next((row["name"] for row in value if row["id"] == default), None)
        elif kind == "groups" and 4 <= size <= 32:
            bits = int.from_bytes(data, "little")
            value = [group for group in _CAP_DETAIL_ORDER if bits & (1 << _CAP_SECTIONS[group])]
        elif kind in ("u32", "i32", "nullable_u32", "levels", "oc") and size == 4:
            value = int.from_bytes(data, "little", signed=kind == "i32")
            if kind == "levels":
                value = [value] if value else []
            elif kind == "oc":
                if value >= len(_CAP_ENUMS[kind]):
                    raise ValueError("unknown overcurrent capability")
                value = copy.deepcopy(_CAP_ENUMS[kind][value])
        elif kind == "range_i32" and size == 8:
            lower = int.from_bytes(data[:4], "little", signed=True)
            upper = int.from_bytes(data[4:], "little", signed=True)
            if lower > upper:
                raise ValueError("reversed capability range")
            value = {"min": lower, "max": upper}
        elif kind == "ratio" and size == 8:
            num, den = int.from_bytes(data[:4], "little"), int.from_bytes(data[4:], "little")
            if not den:
                raise ValueError("zero capability scale denominator")
            value = num // den if num % den == 0 else (num * 1000000 // den) / 1000000
        elif kind == "4u32" and size == 16:
            value = [int.from_bytes(data[i:i + 4], "little") for i in range(0, 16, 4)]
        else:
            raise ValueError("invalid capability field type or width")
        values[name] = value

    if section == "options":
        values["eth_info"] = None
        if "ip" in values:
            values["eth_info"] = {"module": values.get("eth_module", "USR-TCP232-T0"), "firmware_version": values.get("eth_version"),
                                  "mac_address": values.get("mac"), "configured_ipv4_address": values["ip"],
                                  "subnet_mask": values["mask"], "gateway": values["gateway"],
                                  "tcp_server_port": values["tcp_port"], "web_config_url": "http://" + values["ip"] + "/",
                                  "configuration_verified": values["verified"]}
        if "eth_error_text" in values:
            values["eth_info"] = {"configuration_verified": False, "configuration_error": values["eth_error_text"]}
        values["wifi_info"] = None
        if "wifi_module" in values:
            values["wifi_info"] = {"module": values["wifi_module"], "firmware_version": values.get("wifi_version"),
                                   "mac_address": values.get("wifi_mac"), "ssid": values.get("ssid"), "ipv4_address": values.get("wifi_ip")}

    def expand(node):
        if isinstance(node, dict):
            return {k: expand(v) for k, v in node.items()
                    if not (isinstance(v, str) and v.startswith("$?") and v[2:] not in values)}
        if isinstance(node, list):
            return [expand(item) for item in node]
        if isinstance(node, str) and node.startswith("$"):
            return values[node[2:] if node.startswith("$?") else node[1:]]
        return node

    return expand(template)


_CAPABILITY_NAMES = (
    "power", "measurement", "board_temperature", "usb2_data_switch",
    "usb3_data_switch", "upstream_host_switch", "overcurrent",
    "current_limit_switch", "identify", "device_alias", "channel_names",
    "button_control", "auto_restore", "interlock", "authentication", "debug_log", "alerts",
)
_FEATURE_CAPABILITY = {
    "adc": "measurement", "usb2_data_switch": "usb2_data_switch",
    "usb3_data_switch": "usb3_data_switch", "upstream_host_switch": "upstream_host_switch",
    "ilim_switch": "current_limit_switch", "overcurrent": "overcurrent",
    "board_temperature": "board_temperature",
}

_MEASUREMENT_FILTER_NAMES = tuple(row['name'] for row in _CAP_ENUMS['filter_modes'])


def _profile_fields(source, names):
    """Copy declared fields, including explicit false and null values."""
    return {new: source[old] for old, new in names.items() if old in source}


def _profile_group(value):
    if isinstance(value, dict):
        return value
    if type(value) is bool:
        return {'supported': value}
    return {}



_CHANNEL_SUPPORT = {
        'power': 'port_power_switchable', 'usb2_data_switch': 'usb2_data_connection_switchable',
        'usb3_data_switch': 'usb3_data_connection_switchable',
        'interlock': 'power_interlock_configurable', 'auto_restore': 'port_state_restore_configurable',
        'mode_power_cycle': 'mode_change_cycles_vbus',
        'bc12': 'bc12_configurable', 'current_limit_switch': 'current_limit_selectable', 'keep_connection': 'keep_data_connection_supported'}

_DEFAULT_SUPPORT = {
        'default_power': 'default_power_state_configurable', 'default_data': 'usb2_data_default_connection_configurable',
        'default_usb3_data': 'usb3_data_default_connection_configurable'}

_DEVICE_SUPPORT = {
        'supported': 'device_details_readable', 'address': 'device_address_configurable',
        'reboot': 'device_reboot_supported', 'factory_reset': 'factory_reset_supported',
        'reset_hub': 'hub_reset_supported', 'port_link_report': 'port_link_report'}

_MANAGEMENT_SUPPORT = {
        'identify': 'device_identification_supported', 'debug_log': 'debug_log_stream_supported', 'button_control': 'physical_buttons_configurable',
        'device_alias': 'device_alias_configurable', 'channel_names': 'channel_names_configurable',
        'port_device_info_supported': 'port_device_info_supported'}

_MEASUREMENT_SUPPORT = {
    'voltage': 'voltage_readable',
    'current': 'current_readable',
    'power': 'power_readable',
    'stream': 'measurement_stream_supported',
    'capture': 'batch_capture_supported',
    'sample_rates': 'sample_rates_sps',
}

_ALERT_TYPE_NAMES = {'oc': 'overcurrent', 'uc': 'undercurrent', 'ov': 'overvoltage', 'uv': 'undervoltage', 'op': 'overpower'}
_ALERT_TYPE_CODES = {name: code for code, name in _ALERT_TYPE_NAMES.items()}

_ALERT_SUPPORT = {
    'samples': 'allowed_consecutive_sample_counts',
    'actions': 'supported_actions',
    'events': 'alert_event_subscription_supported',
}


def _merge_profile(target, fragment):
    for key, value in fragment.items():
        if key not in target:
            target[key] = value
        elif isinstance(value, dict) and isinstance(target[key], dict):
            _merge_profile(target[key], value)
        elif target[key] != value or type(target[key]) is not type(value):
            raise ValueError("Conflicting capability fragments")


class _DeviceCapabilityFields(dict):
    """Keep the device document and its SDK control fields in one cache entry."""

    def __init__(self, profile):
        self.profile = profile
        caps = profile['capabilities']
        identity = profile['identity']
        protocol = profile['protocol']
        specs = profile['specifications']
        defaults = profile['factory_defaults']
        super().__init__(schema=2, protocol={'version': protocol.get('version')},
                         channels=specs['channel_count'], detail_groups=protocol['advertised_detail_groups'])
        self.update(_profile_fields(identity, {'model': 'model', 'subtype_mask': 'subtype', 'type': 'type'}))
        self['usb_hub'] = dict(caps.get('usb_hub', {}), **identity.get('usb_hub', {}))
        self['usb_hub'].update(_profile_fields(specs, {'usb_hub_max_speed_mbps': 'speed'}))
        self.update(_profile_fields(caps, {'authentication': 'authentication', 'system_temperature': 'board_temperature',
                                         'overcurrent': 'overcurrent'}))
        if 'indicators' in caps:
            self['indicators'] = copy.deepcopy(caps['indicators'])
        channel = caps.get('channel_control', {})
        management = caps.get('device_management', {})
        host = caps.get('upstream_host', {})
        self.update(_unpack_fields(channel, _CHANNEL_SUPPORT))
        self.update(_unpack_fields(management, _MANAGEMENT_SUPPORT))
        self.update(_profile_fields(host, {'host_selection_supported': 'upstream_host_switch'}))
        device = _unpack_fields(channel, _DEFAULT_SUPPORT)
        device.update(_unpack_fields(management, _DEVICE_SUPPORT))
        if host:
            device['upstream_host'] = _profile_fields(host, {'host_selection_supported': 'supported', 'allowed_host_ids': 'values'})
        device.update(_profile_fields(specs, {'port_max_current_ma': 'port_max_current_ma', 'power_on_stagger_ms': 'power_on_stagger_ms'}))
        device['diagnostics'] = profile['diagnostics']
        # Schema 2 implements these operations in the common protocol.
        self['channel_status_mask'] = True
        device.update(default_status_mask=specs['channel_count'] <= 12, bootloader_entry=True)
        self['device'] = device
        measure = dict(caps['measurement'])
        measure.update(_unpack_fields(measure, _MEASUREMENT_SUPPORT))
        if 'measurement' in specs:
            quantities = copy.deepcopy(specs['measurement'])
            for spec in quantities.values():
                spec.update(_profile_fields(spec, {'protocol_step': 'wire_step'}))
                if 'nominal_range' in spec:
                    bounds = spec['nominal_range']
                    spec['nominal_span'] = [bounds['min'], bounds['max']]
                if isinstance(spec.get('adc_lsb'), dict):
                    scale = spec['adc_lsb']
                    spec['adc_lsb'] = [scale['numerator'], scale['denominator']]
            measure['specs'] = quantities
        filtering = measure.get('filtering', {})
        profiles = filtering.get('profiles', [])
        if profiles:
            measure['filters'] = [row['name'] for row in profiles]
            average = dict(filtering.get('software_average', {}))
            averaged = [row for row in profiles if row['software_samples'] > 1]
            average.update(points=[row['software_samples'] for row in averaged],
                           enabled_when=[row['name'] for row in averaged],
                           profiles=[[row['id'], row['hardware_samples'], row['software_samples']] for row in profiles])
            measure['software_average'] = average
        elif 'names' in filtering:
            measure['filters'] = filtering['names']
        measure.update(_profile_fields(defaults.get('measurement', {}), {'filter': 'default_filter'}))
        self['measurement'] = measure
        alert = dict(caps['alerts'])
        alert.update(_unpack_fields(alert, _ALERT_SUPPORT))
        if alert.get('supported') is True:
            alert.update(controllable=True, channel_mask=measure.get('channel_mask', 0),
                         defaults_query=True, clear_history=True, clear_lock=True, retry_on_power_on=True)
        if isinstance(alert.get('types'), dict):
            types = {_ALERT_TYPE_CODES.get(name, name): entry for name, entry in alert['types'].items()}
            alert['thresholds'] = {name: entry['threshold'] for name, entry in types.items() if 'threshold' in entry}
            alert['types'] = list(types)
        if 'alerts' in defaults:
            alert['defaults'] = {}
            for name, rule in defaults['alerts'].items():
                item = dict(rule)
                item.update(_profile_fields(item, {'consecutive_samples': 'samples'}))
                if 'threshold' in item:
                    item['threshold'] = item['threshold']['value']
                alert['defaults'][_ALERT_TYPE_CODES.get(name, name)] = item
        self['alerts'] = alert


def _unpack_fields(source, mapping):
    return {old: source[new] for old, new in mapping.items() if new in source}
