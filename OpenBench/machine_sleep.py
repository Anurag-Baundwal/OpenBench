# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #
#                                                                             #
#   OpenBench is a chess engine testing framework authored by Andrew Grant.   #
#   <https://github.com/AndyGrant/OpenBench>           <andrew@grantnet.us>   #
#                                                                             #
#   OpenBench is free software: you can redistribute it and/or modify         #
#   it under the terms of the GNU General Public License as published by      #
#   the Free Software Foundation, either version 3 of the License, or         #
#   (at your option) any later version.                                       #
#                                                                             #
#   OpenBench is distributed in the hope that it will be useful,              #
#   but WITHOUT ANY WARRANTY; without even the implied warranty of            #
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the             #
#   GNU General Public License for more details.                              #
#                                                                             #
#   You should have received a copy of the GNU General Public License         #
#   along with this program.  If not, see <http://www.gnu.org/licenses/>.     #
#                                                                             #
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #

# Remote Sleep and Wake for Machines, from the Machines pages.
#
# Machine.sleep holds the last order given to a Machine:
#   ''       awake
#   'NOW'    asleep from Machine.sleep_at on. A sleep_at still to come is a timer
#   'FINISH' asleep once its current Workload is done
#   'WAKE'   woken, until the Machine next asks for a Workload
#
# A sleeping Machine is given no Workloads. Its Client keeps asking for one every
# minute, as an idle Client does, so a Wake reaches it within a minute, and each
# request keeps the Machine on the Machines page. A Machine due to sleep in the
# middle of a Workload is sent the same 'stop' as when its Test ends, at its next
# report (every 30 seconds). A Datagen Workload then keeps and compresses its data.
#
# Orders belong to a device. A Client that restarts gets a new Machine, which
# takes the order of the latest Machine with the same device id, so a sleeping
# Machine stays asleep through Client updates.

import re

import OpenBench.views

from django.db.models import Q
from django.utils import timezone

from OpenBench.models import Machine, Profile

ACTIONS     = ('SLEEP', 'FINISH', 'WAKE', 'CANCEL', 'TIMER')
MAX_MINUTES = 7 * 24 * 60

def sleep_due(machine):
    return machine.sleep == 'NOW' and machine.sleep_at is not None and machine.sleep_at <= timezone.now()

def asleep_on_request(machine):

    # Called when the Machine asks for a Workload. Returns True if it must not get
    # one. Orders are changed with conditional updates, so that an order given on
    # the site at the same moment is never overwritten

    if machine.sleep == 'FINISH':
        now = timezone.now()
        if Machine.objects.filter(id=machine.id, sleep='FINISH').update(sleep='NOW', sleep_at=now):
            machine.sleep, machine.sleep_at = 'NOW', now

    elif machine.sleep == 'WAKE':
        if Machine.objects.filter(id=machine.id, sleep='WAKE').update(sleep=''):
            machine.sleep = ''

    if not sleep_due(machine):
        return False

    # No Workload, and save the request's time, which keeps it on the Machines page
    machine.workload = 0
    machine.save(update_fields=['workload', 'updated'])
    return True

def inherit_order(machine):

    # A new Machine takes the order of the latest Machine of the same device
    if machine.device:
        previous = Machine.objects.filter(user=machine.user, device=machine.device).order_by('-id').first()
        if previous:
            machine.sleep, machine.sleep_at = previous.sleep, previous.sleep_at

def status(machine):

    # Returns one of working, idle, timer, stopping, finishing, asleep or waking,
    # and the time that goes with it, as seconds since the epoch, or None

    epoch = int(machine.sleep_at.timestamp()) if machine.sleep_at else None

    if machine.sleep == 'WAKE':
        return 'waking', None

    if machine.sleep == 'FINISH':
        return ('finishing' if machine.workload else 'stopping'), None

    if machine.sleep == 'NOW' and not sleep_due(machine):
        return 'timer', epoch

    if machine.sleep == 'NOW':
        return ('stopping' if machine.workload else 'asleep'), epoch

    return ('working' if machine.workload else 'idle'), None

def parse_minutes(text):

    # A bare number is minutes. Hours are given as 3h, 1.5h, 2h 30m, 2h 30 or 1:30.
    # Returns None when the text is none of these

    text = text.strip().lower()

    if re.fullmatch(r'\d+', text):
        return int(text)

    if (match := re.fullmatch(r'(\d+):([0-5]\d)', text)):
        return int(match.group(1)) * 60 + int(match.group(2))

    pattern = r'(?:(\d+(?:\.\d+)?)\s*h(?:ours?|rs?)?)?\s*(?:(\d+)\s*(?:m(?:in(?:ute)?s?)?)?)?'
    if (match := re.fullmatch(pattern, text)) and (match.group(1) or match.group(2)):
        return round(float(match.group(1) or 0) * 60) + int(match.group(2) or 0)

    return None

def spell_minutes(total):
    hours, minutes = divmod(total, 60)
    parts  = ['%d hour%s'   % (hours,   '' if hours   == 1 else 's')] if hours   else []
    parts += ['%d minute%s' % (minutes, '' if minutes == 1 else 's')] if minutes else []
    return ' '.join(parts)

def machine_list(ids):
    ids = [str(x) for x in ids]
    if len(ids) == 1:
        return 'Machine %s' % (ids[0])
    return 'Machines %s and %s' % (', '.join(ids[:-1]), ids[-1])

def control_machines(request):

    # POST from the Machines pages: an action, the ticked Machines, and for TIMER
    # a duration. Returns to the page it came from, with one line per outcome

    back = request.POST.get('next', '')
    back = back if re.fullmatch(r'/machines/(\d+/)?', back) else '/machines/'

    if request.method != 'POST':
        return OpenBench.views.redirect(request, back)

    if not request.user.is_authenticated:
        return OpenBench.views.redirect(request, '/login/', error='Only users may put Machines to sleep or wake them')

    action = request.POST.get('action', '')
    if action not in ACTIONS:
        return OpenBench.views.redirect(request, back, error='Unknown Machine action')

    try: ids = sorted(set(int(x) for x in request.POST.getlist('machines')))
    except ValueError: ids = []

    if not ids:
        return OpenBench.views.redirect(request, back, error='Tick the Machines to act on first')

    minutes = None
    if action == 'TIMER':
        minutes = parse_minutes(request.POST.get('duration', ''))
        if minutes is None:
            return OpenBench.views.redirect(request, back,
                error='The sleep timer takes minutes (90), or hours as 3h, 1.5h, 2h 30m or 1:30')
        if not 1 <= minutes <= MAX_MINUTES:
            return OpenBench.views.redirect(request, back, error='The sleep timer must be between 1 minute and 7 days')

    # Approvers may act on any Machine, other users on their own
    profile  = Profile.objects.filter(user=request.user).first()
    anyone   = request.user.is_superuser or bool(profile and (profile.approver or profile.superuser))
    machines = Machine.objects.filter(id__in=ids)
    if not anyone:
        machines = machines.filter(user=request.user)

    outcomes = { key : [] for key in ('slept', 'finish', 'timed', 'woken', 'cancelled', 'asleep', 'awake', 'untimed') }
    now      = timezone.now()

    for machine in machines:

        state, _ = status(machine)
        asleep   = state in ('asleep', 'stopping', 'finishing')

        if action == 'SLEEP':
            if state in ('asleep', 'stopping'): outcomes['asleep'].append(machine.id); continue
            machine.sleep, machine.sleep_at = 'NOW', now
            outcomes['slept'].append(machine.id)

        elif action == 'FINISH':
            if asleep: outcomes['asleep'].append(machine.id); continue
            machine.sleep, machine.sleep_at = 'FINISH', None
            outcomes['finish'].append(machine.id)

        elif action == 'TIMER':
            if asleep: outcomes['asleep'].append(machine.id); continue
            machine.sleep, machine.sleep_at = 'NOW', now + timezone.timedelta(minutes=minutes)
            outcomes['timed'].append(machine.id)

        elif action == 'WAKE':
            if not asleep: outcomes['awake'].append(machine.id); continue
            # One still on a Workload just carries on; one with none waits for its next request
            machine.sleep, machine.sleep_at = ('' if machine.workload else 'WAKE'), None
            outcomes['woken'].append(machine.id)

        elif action == 'CANCEL':
            if state != 'timer': outcomes['untimed'].append(machine.id); continue
            machine.sleep, machine.sleep_at = '', None
            outcomes['cancelled'].append(machine.id)

        machine.save(update_fields=['sleep', 'sleep_at'])

    its = lambda ids: 'its' if len(ids) == 1 else 'their'
    is_ = lambda ids: 'is'  if len(ids) == 1 else 'are'

    sentences = {
        'slept'     : lambda ids: '%s will go to sleep at %s next report, within 30 seconds' % (machine_list(ids), its(ids)),
        'finish'    : lambda ids: '%s will go to sleep after finishing %s current workload' % (machine_list(ids), its(ids)),
        'timed'     : lambda ids: '%s will go to sleep in %s' % (machine_list(ids), spell_minutes(minutes)),
        'woken'     : lambda ids: '%s will wake up at %s next check-in, within a minute' % (machine_list(ids), its(ids)),
        'cancelled' : lambda ids: 'The sleep timer%s for %s %s cancelled' % ('' if len(ids) == 1 else 's', machine_list(ids).replace('M', 'm', 1), 'was' if len(ids) == 1 else 'were'),
        'asleep'    : lambda ids: '%s %s already asleep or going to sleep' % (machine_list(ids), is_(ids)),
        'awake'     : lambda ids: '%s %s already awake' % (machine_list(ids), is_(ids)),
        'untimed'   : lambda ids: '%s %s no sleep timer' % (machine_list(ids), 'has' if len(ids) == 1 else 'have'),
    }

    lines   = [sentences[key](found) for key, found in outcomes.items() if found]
    allowed = set(machine.id for machine in machines)
    if (refused := [x for x in ids if x not in allowed]):
        lines.append('%s cannot be changed by you, or no longer exist%s' % (machine_list(refused), '' if len(refused) > 1 else 's'))

    return OpenBench.views.redirect(request, back, status='\n'.join(lines))
