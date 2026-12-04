# Data Line Control Demo

`examples/extras/dataline_control.py`

## What it does

Disconnects the USB2.0 data lines of the first channel, waits 2 seconds, then
reconnects them — while **power stays on the whole time**. Watch the
USB2.0 downstream device re-enumerate without losing power.

This is the signature capability that separates SmartUSBHub from a plain
USB hub: software control of the data lines independent of power.

## Prerequisites

- Python 3.7+, SDK installed or source checkout
- A SmartUSBHub that supports USB2.0 data line switching, with a USB2.0 device
  connected to channel 1

## Run

```shell
python examples/extras/dataline_control.py
```

## Expected output

```
Product: HBP_USB2_4CH  Channel under test: 1
disconnect USB2 data lines (power stays on)
USB2 data line status: {1: 0}
reconnect USB2 data lines
USB2 data line status: {1: 1}
```

## Key APIs

| API | Purpose |
| --- | --- |
| `set_channel_usb2_dataline(ch, state=0/1)` | Disconnect or reconnect the channel's USB2.0 data lines |
| `get_channel_usb2_dataline_status(ch)` | Read back the USB2.0 data line state |
| `set_channel_power(ch, state=1)` | Power on first — the demo keeps power on throughout |

## Notes

- Typical uses: force a USB device to re-enumerate without physically
  replugging it, recover a hung device remotely, or scripted device
  toggling in test benches.
