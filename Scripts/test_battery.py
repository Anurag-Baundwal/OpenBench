"""Run with python manage.py test Scripts.test_battery."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from OpenBench.models import Machine, ServerState

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Client'))
import battery


class Readings(SimpleTestCase):
    @patch('battery.platform.system', return_value='Android')
    @patch('battery.shutil.which', return_value='termux-battery-status')
    @patch('battery.subprocess.check_output')
    def test_termux(self, command, *_):
        command.return_value = b'{"percentage":0,"plugged":"UNPLUGGED","status":"DISCHARGING"}'
        self.assertEqual(battery.read(), (0, 'discharging'))
        command.return_value = b'{"percentage":37,"plugged":"PLUGGED_USB","status":"NOT_CHARGING"}'
        self.assertEqual(battery.read(), (37, 'plugged'))
        command.return_value = b'{"percentage":37,"status":"CHARGING"}'
        self.assertEqual(battery.read(), (37, 'charging'))

    @patch('battery.psutil.sensors_battery')
    def test_laptop_and_desktop(self, sensor):
        sensor.return_value = None
        self.assertIsNone(battery.read())
        sensor.return_value = SimpleNamespace(percent=71.2, power_plugged=True)
        with patch('battery.charging', return_value=False):
            self.assertEqual(battery.read(), (71, 'plugged'))

    @patch('battery.read', side_effect=[(10, 'discharging'), OSError()])
    @patch('battery.time.monotonic', side_effect=[1, 2, 31])
    def test_cache_and_failure(self, clock, read):
        with patch.object(battery, '_last_read', -100), patch.object(battery, '_payload', {}):
            self.assertEqual(battery.report()['battery_percent'], 10)
            self.assertEqual(battery.report()['battery_percent'], 10)
            self.assertEqual(battery.report(), {})


class Machines(TestCase):
    def setUp(self):
        self.machine = Machine.objects.create(user=User.objects.create(username='owner'), secret='test',
            info={'client_ver': 77, 'OPENBENCH_CONFIG_CHECKSUM': ServerState.checksum()})
        self.data = dict(machine_id=self.machine.pk, secret='test', test_id=1)

    def post(self, endpoint='clientHeartbeat', **data):
        response = self.client.post('/' + endpoint + '/', {**self.data, **data})
        self.machine.refresh_from_db()
        return response.json()

    def test_column(self):
        for percent, state, marker in [(0, 'discharging', 'battery-low'), (15, 'discharging', 'battery-low'),
                                       (16, 'discharging', 'discharging warning'), (30, 'discharging', 'discharging warning'),
                                       (12, 'charging', 'battery charging'), (100, 'plugged', 'plugged full')]:
            self.post(battery_percent=percent, battery_state=state)
            html = render_to_string('OpenBench/machines.html', {'machines': [self.machine]})
            self.assertIn(marker, html)
            self.assertIn(str(percent) + '%', html)
            if state != 'discharging':
                self.assertNotIn('class="battery-low"', html)
        self.post(battery_percent=101, battery_state='charging')
        self.assertIsNone(self.machine.info['battery'])
        self.assertIn('&mdash;', render_to_string('OpenBench/machines.html', {'machines': [self.machine]}))

    def test_asleep(self):
        self.machine.sleep, self.machine.sleep_at = 'NOW', timezone.now()
        self.machine.save()
        self.assertEqual(self.post('clientGetWorkload', battery_percent=90, battery_state='charging'), {'sleep': True})
        self.assertEqual(self.machine.info['battery']['percent'], 90)
        self.assertEqual(self.machine.sleep, 'NOW')

    @patch('OpenBench.utils.update_test', return_value={})
    def test_results_and_upgrade(self, update):
        self.post('clientSubmitResults', battery_percent=33, battery_state='discharging')
        self.assertEqual(self.machine.info['battery']['percent'], 33)
        self.machine.info['client_ver'] = 76
        self.machine.save()
        self.assertEqual(self.post('clientSubmitResults'), {})
        self.assertIn('Bad Client Version', self.post('clientGetWorkload')['error'])
