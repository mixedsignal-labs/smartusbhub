# Copyright (c) 2026 MixedSignalLab
# SPDX-License-Identifier: LicenseRef-MixedSignalLab-SmartUSBHub-SDK
# Author: zhang <mixedsignallab@outlook.com>
# Website: https://www.mixedsignallab.com
# See LICENSE for license terms and NOTICE for attribution.

"""Synchronize commands on the existing device lock."""

from functools import wraps


def synchronized(method):
    """
    Hold ``self.lock`` for the whole method when ``ENABLE_SYNC_LOCK`` is True.
    """

    @wraps(method)
    def _synchronized(self, *args, **kwargs):
        # Read the public switch at call time so applications can toggle it.
        from . import ENABLE_SYNC_LOCK
        if ENABLE_SYNC_LOCK:
            with self.lock:
                return method(self, *args, **kwargs)
        return method(self, *args, **kwargs)
    return _synchronized
