# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# See LICENSE for license terms and NOTICE for attribution.

"""Read or select the active upstream data host on a dual-host SmartUSBHub.

    python examples/extras/upstream_host_switch.py
    python examples/extras/upstream_host_switch.py --host 2

Switching moves the downstream USB devices to the selected host and may
interrupt active transfers. The current firmware saves the selection.
"""

import argparse
from pathlib import Path
import sys

project_root = Path(__file__).resolve().parents[2]
if (project_root / "smartusbhub" / "__init__.py").is_file():
    sys.path.insert(0, str(project_root))

from smartusbhub import SmartUSBHub, SmartUSBHubError


def main():
    parser = argparse.ArgumentParser(description="Read or switch the upstream USB data host.")
    parser.add_argument("--port", help="SmartUSBHub CMD serial port (required if several hubs are connected)")
    parser.add_argument("--host", type=int, choices=(1, 2), help="select Host1 or Host2; omit to query")
    args = parser.parse_args()

    port = args.port
    if port is None:
        candidates = SmartUSBHub.scan_candidates()
        if len(candidates) != 1:
            parser.exit(1, "Connect one SmartUSBHub CMD port or specify --port.\n")
        port = candidates[0]["port"]

    try:
        with SmartUSBHub.connect(port) as hub:
            current = hub.get_upstream_host()
            if current is None:
                parser.exit(1, "Could not read the active upstream host.\n")
            active = "disconnected" if current == 0 else f"Host{current}"
            print(f"Current upstream: {active}")
            if args.host is None or args.host == current:
                return

            acknowledged = hub.set_upstream_host(args.host)
            confirmed = hub.get_upstream_host()
            if not acknowledged or confirmed != args.host:
                parser.exit(1, f"Switch to Host{args.host} was not confirmed (readback: {confirmed}).\n")
            print(f"Active upstream: Host{confirmed}")
    except SmartUSBHubError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
