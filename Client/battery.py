"""Optional battery readings for the Machines page."""

import json
import os
import platform
import re
import shutil
import subprocess
import time
from pathlib import Path

import psutil


def charging(system):
    if system == 'Windows':
        import ctypes
        from ctypes import wintypes

        class PowerStatus(ctypes.Structure):
            _fields_ = [('ac', ctypes.c_ubyte), ('flags', ctypes.c_ubyte),
                        ('percent', ctypes.c_ubyte), ('reserved', ctypes.c_ubyte),
                        ('remaining', wintypes.DWORD), ('full', wintypes.DWORD)]

        status = PowerStatus()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return status.flags != 255 and bool(status.flags & 8)

    elif system == 'Darwin':
        output = subprocess.check_output(['/usr/bin/pmset', '-g', 'batt'], timeout=2, text=True)
        return bool(re.search(r'%; *charging;', output))

    elif system == 'Linux':
        for path in Path('/sys/class/power_supply').glob('*/status'):
            if path.parent.joinpath('type').read_text().strip() == 'Battery' and path.read_text().strip() == 'Charging':
                return True

    return False


def read():
    system = platform.system()
    if system == 'Android' or 'ANDROID_ROOT' in os.environ:
        if shutil.which('termux-battery-status'):
            data = json.loads(subprocess.check_output(['termux-battery-status'], timeout=2))
            if data.get('status') == 'CHARGING':
                return data['percentage'], 'charging'
            if data.get('plugged', '').startswith('PLUGGED_') or data.get('status') == 'FULL':
                return data['percentage'], 'plugged'
            if data.get('plugged') == 'UNPLUGGED' or data.get('status') == 'DISCHARGING':
                return data['percentage'], 'discharging'
            return data['percentage'], 'unknown'

    battery = psutil.sensors_battery()
    if battery is None:
        return None
    if battery.power_plugged is None:
        return round(battery.percent), 'unknown'
    if not battery.power_plugged:
        return round(battery.percent), 'discharging'

    # External power does not necessarily mean the battery is charging.
    try:
        if charging(system):
            return round(battery.percent), 'charging'
    except (OSError, subprocess.SubprocessError):
        pass
    return round(battery.percent), 'plugged'


_last_read = float('-inf')
_payload = {}


def report():
    global _last_read, _payload

    # A final results submission and the next workload request can be seconds apart.
    now = time.monotonic()
    if now - _last_read >= 25:
        _last_read = now
        _payload = {}
        try:
            reading = read()
            if reading and 0 <= reading[0] <= 100:
                _payload = {'battery_percent': reading[0], 'battery_state': reading[1]}
        except Exception:
            # Missing permissions, unsupported hardware and API failures must never stop play.
            pass
    return _payload
