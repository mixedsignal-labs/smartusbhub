# Power-On Defaults Demo

`examples/extras/power_on_defaults.py`

## What it does

Configures every channel's power-on default to "power ON + USB2 data lines
connected", then reads the settings back to confirm.

These defaults are stored in the hub's non-volatile memory and applied
automatically every time the hub powers up (or a channel is re-enabled).
It is a one-time configuration, not something you need to run repeatedly.

## Prerequisites

- Python 3.7+, SDK installed or source checkout
- A SmartUSBHub that supports setting USB2 power-on data defaults, connected over USB

## Run

```shell
python examples/extras/power_on_defaults.py
```

## Expected output

```
set defaults: power ON, USB2 data lines connected
default power status : {1: {'enabled': 1, 'value': 1}, ...}
default USB2 dataline: {1: {'enabled': 1, 'value': 1}, ...}
```

## Key APIs

| API | Purpose |
| --- | --- |
| `set_default_power_status(*channels, enable=1, status=1)` | Default power state applied at power-on; `enable` controls whether the rule is active, `status` is ON/OFF |
| `set_default_usb2_dataline_status(*channels, enable=1, status=1)` | Default USB2 data line state applied at power-on |
| `get_default_power_status(*channels)` / `get_default_usb2_dataline_status(*channels)` | Read back the stored defaults |

## Notes

- The write goes to flash memory — settings survive power cycles.
- To make channels default to OFF at power-on, use `status=0` in
  `set_default_power_status()`.
- These settings can also be changed from the SmartUSBHub app; this demo
  shows how to do it programmatically.
