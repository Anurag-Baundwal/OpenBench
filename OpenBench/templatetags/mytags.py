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

import django
import math
import re

from django.utils.html import format_html

import OpenBench.config
import OpenBench.machine_sleep
import OpenBench.models
import OpenBench.spsa_utils
import OpenBench.stats
import OpenBench.utils

def oneDigitPrecision(value):
    try:
        value = round(value, 1)
        if '.' not in str(value):
            return str(value) + '.0'
        pre, post = str(value).split('.')
        post += '0'
        return pre + '.' + post[0:1]
    except:
        return value

def twoDigitPrecision(value):
    try:
        value = round(value, 2)
        if '.' not in str(value):
            return str(value) + '.00'
        pre, post = str(value).split('.')
        post += '00'
        return pre + '.' + post[0:2]
    except:
        return value

def gitDiffLink(test):

    # Engines served from a local git repository have no web page to compare commits on
    if test.dev.source.startswith('/clientGetSource/'):
        return '#'

    repo = OpenBench.utils.path_join(*test.dev.source.split('/')[:-2])
    repo = repo.replace('://api.github.com', '://github.com').replace('/repos/', '/')

    if test.test_mode == 'SPSA':
        return OpenBench.utils.path_join(repo, 'compare', test.dev.sha[:8])

    return OpenBench.utils.path_join(repo, 'compare',
        '{0}..{1}'.format(test.base.sha[:8], test.dev.sha[:8]))

## FFA tests (Test.ffa): SPRT and GAMES tests of 4-player free-for-all engines.
## Results are groups of 4 games scored by pairwise placement (see OpenBench.stats.FfaSPRT)

def ffaElo(test):
    return OpenBench.stats.FfaElo(test.ffa_groups, test.ffa_sum, test.ffa_sumsq)

def ffaPlaces(test):
    places = (test.ffa_p1, test.ffa_p2, test.ffa_p3, test.ffa_p4)
    total  = max(1, sum(places))
    return '/'.join('%d' % (round(100 * x / total)) for x in places) + '%'

def ffaLines(test):

    # Lines shared by the Test pages and the Workers' output
    lower, elo, upper = ffaElo(test)
    score = test.ffa_sum / test.ffa_groups if test.ffa_groups else 0.5
    return {
        'elo'    : 'Elo: %0.2f +- %0.2f (95%%) [%0.2f, %0.2f]' % (elo, max(upper - elo, elo - lower), lower, upper),
        'games'  : 'Groups: %d Games: %d Score: %0.4f' % (test.ffa_groups, test.games, score),
        'pairs'  : 'Pairs W: %d L: %d D: %d' % (test.wins, test.losses, test.draws),
        'places' : 'Dev places 1st/2nd/3rd/4th: %s' % (ffaPlaces(test)),
        'llr'    : 'LLR: %0.2f (%0.2f, %0.2f) [%0.2f, %0.2f]' % (
            test.currentllr, test.lowerllr, test.upperllr, test.elolower, test.eloupper),
    }

def shortStatBlock(test):

    if test.ffa and test.test_mode in ('SPRT', 'GAMES'):
        lines = ffaLines(test)
        first = [lines['elo'], lines['llr']] if test.test_mode == 'SPRT' else [lines['elo']]
        return '\n'.join(first + [lines['games'], lines['pairs'], lines['places']])

    tri_line   = 'Games: %d W: %d L: %d D: %d' % test.as_nwld()
    penta_line = 'Ptnml(0-2): %d, %d, %d, %d, %d' % test.as_penta()

    if test.test_mode == 'SPSA':
        spsa_run = test.spsa_run # Avoid extra database accesses
        statlines = [
            'Tuning %d Parameters' % (spsa_run.parameters.count()),
            '%d/%d Iterations' % (test.games / (2 * spsa_run.pairs_per), spsa_run.iterations),
            '%d/%d Games Played' % (test.games, 2 * spsa_run.iterations * spsa_run.pairs_per)]

    elif test.test_mode == 'SPRT':
        # Elo and LOS as the Test's page and the Workers show them, so that all three agree
        lower, elo, upper = OpenBench.stats.Elo(test.results())
        _, _, los = fastchessStats(test.results())
        elo_line = 'Elo: %0.2f +- %0.2f (95%%) LOS: %0.1f%%' % (elo, max(upper - elo, elo - lower), 100 * los)
        llr_line = 'LLR: %0.2f (%0.2f, %0.2f) [%0.2f, %0.2f]' % (
            test.currentllr, test.lowerllr, test.upperllr, test.elolower, test.eloupper)
        statlines = [elo_line, llr_line, tri_line, penta_line] if test.use_penta else [elo_line, llr_line, tri_line]

    elif test.test_mode == 'GAMES':
        lower, elo, upper = OpenBench.stats.Elo(test.results())
        elo_line = 'Elo: %0.2f +- %0.2f (95%%) [N=%d]' % (elo, max(upper - elo, elo - lower), test.max_games)
        statlines = [elo_line, tri_line, penta_line] if test.use_penta else [elo_line, tri_line]

    elif test.test_mode == 'DATAGEN':
        status_line = 'Generated %d/%d Games' % (test.games, test.max_games)
        lower, elo, upper = OpenBench.stats.Elo(test.results())
        elo_line = 'Elo: %0.2f +- %0.2f (95%%) [N=%d]' % (elo, max(upper - elo, elo - lower), test.max_games)
        statlines = [status_line, elo_line, penta_line] if test.use_penta else [status_line, elo_line, tri_line]

    return '\n'.join(statlines)

def longStatBlock(test):

    assert test.test_mode != 'SPSA'

    threads     = int(OpenBench.utils.extract_option(test.dev_options, 'Threads'))
    hashmb      = int(OpenBench.utils.extract_option(test.dev_options, 'Hash'))
    timecontrol = test.dev_time_control + ['s', '']['=' in test.dev_time_control]
    type_text   = 'SPRT' if test.test_mode == 'SPRT' else 'Conf'

    if test.ffa and test.test_mode in ('SPRT', 'GAMES'):
        lower, elo, upper = ffaElo(test)
        score = test.ffa_sum / test.ffa_groups if test.ffa_groups else 0.5
        lines = [
            'Elo   | %0.2f +- %0.2f (95%%) [%0.2f, %0.2f]' % (elo, max(upper - elo, elo - lower), lower, upper),
            '%-5s | %s Threads=%d Hash=%dMB, FFA 1v3' % (type_text, timecontrol, threads, hashmb),
        ]
        if test.test_mode == 'SPRT':
            lines.append('LLR   | %0.2f (%0.2f, %0.2f) [%0.2f, %0.2f]' % (
                test.currentllr, test.lowerllr, test.upperllr, test.elolower, test.eloupper))
        lines += [
            'Games | N: %d Groups: %d Score: %0.4f' % (test.games, test.ffa_groups, score),
            'Pairs | W: %d L: %d D: %d' % (test.wins, test.losses, test.draws),
            'Place | 1st/2nd/3rd/4th: %s' % (ffaPlaces(test)),
        ]
        return '\n'.join(lines)

    lower, elo, upper   = OpenBench.stats.Elo(test.results())
    nelo, nelo_error, _ = fastchessStats(test.results())

    lines = [
        'Elo   | %0.2f +- %0.2f (95%%)' % (elo, max(upper - elo, elo - lower)),
        'nElo  | %0.2f +- %0.2f (95%%)' % (nelo, nelo_error),
        '%-5s | %s Threads=%d Hash=%dMB' % (type_text, timecontrol, threads, hashmb),
    ]

    if test.test_mode == 'SPRT':
        lines.append('LLR   | %0.2f (%0.2f, %0.2f) [%0.2f, %0.2f]' % (
            test.currentllr, test.lowerllr, test.upperllr, test.elolower, test.eloupper))

    lines.append('Games | N: %d W: %d L: %d D: %d' % test.as_nwld())

    if test.use_penta:
        lines.append('Penta | [%d, %d, %d, %d, %d]' % test.as_penta())

    return '\n'.join(lines)

def fastchessStats(results):

    # nElo, its 95% error, and LOS, as Fastchess computes them. Shared by the
    # Test's page and the results Workers print, so that the two always agree

    penta = len(results) == 5

    # Mean score and its variance, per game pair for Pentanomial, scaled to [0, 1]
    N   = sum(results)
    div = len(results) - 1
    mu  = sum(i / div * x for i, x in enumerate(results)) / N if N else 0.5
    var = sum((i / div - mu) ** 2 * x for i, x in enumerate(results)) / N if N else 0.0

    # A pair's variance is doubled for nElo
    if var > 0:
        scale      = (800 / math.log(10)) / math.sqrt((2 if penta else 1) * var)
        nelo       = (mu - 0.5) * scale
        nelo_error = 1.959963984540054 * math.sqrt(var / N) * scale
        los        = 0.5 * (1 + math.erf((mu - 0.5) / math.sqrt(2 * var / N)))

    else: # Every result so far is identical, as when only one has been played
        nelo, nelo_error = 0.0, 0.0
        los = 1.0 if mu > 0.5 else 0.0 if mu < 0.5 else 0.5

    return nelo, nelo_error, los

def workerStatBlock(test):

    # Fastchess style results, which Workers print beneath their own "Results of" line
    #
    #   Elo: -3.41 +/- 66.92, nElo: -3.57 +/- 67.43
    #   LOS: 45.87 %, DrawRatio: 52.94 %, PairsRatio: 1.00
    #   Games: 102, Wins: 50, Losses: 51, Draws: 1, Points: 50.5 (49.51 %)
    #   Ptnml(0-2): [12, 0, 27, 1, 11]
    #   LLR: -0.01 (-0.4%) (-2.94, 2.94) [0.00, 3.00]

    assert test.test_mode != 'SPSA'

    if test.ffa and test.test_mode in ('SPRT', 'GAMES'):
        lines = ffaLines(test)
        out   = [lines['elo'], lines['games'], lines['pairs'], lines['places']]
        if test.test_mode == 'SPRT':
            llr      = test.currentllr
            progress = llr / test.upperllr if llr >= 0 else -llr / test.lowerllr
            out.append('LLR: %.2f (%.1f%%) (%.2f, %.2f) [%.2f, %.2f]' % (
                llr, 100 * progress, test.lowerllr, test.upperllr, test.elolower, test.eloupper))
        return '\n'.join(out)

    results = test.results()
    penta   = len(results) == 5
    games, wins, losses, draws = test.as_nwld()

    # Elo and nElo are computed as on the Test's page, so that the two always agree
    lower, elo, upper     = OpenBench.stats.Elo(results)
    nelo, nelo_error, los = fastchessStats(results)

    # Fastchess shows "inf" or "nan" when nothing is being divided by
    def ratio(a, b):
        return a / b if b else math.inf if a else math.nan

    # As in Fastchess, DrawRatio is the share of game pairs scoring one point for Pentanomial.
    # The Test's DD count holds both Win-Loss and Draw-Draw pairs, which score the same
    if penta:
        LL, LD, DD, DW, WW = results
        los_line = 'LOS: %.2f %%, DrawRatio: %.2f %%, PairsRatio: %.2f' % (
            100 * los, 100 * ratio(DD, sum(results)), ratio(WW + DW, LL + LD))

    else: # Fastchess counts drawn games when not reporting game pairs
        los_line = 'LOS: %.2f %%, DrawRatio: %.2f %%' % (100 * los, 100 * ratio(draws, games))

    points = wins + draws / 2
    lines  = [
        'Elo: %.2f +/- %.2f, nElo: %.2f +/- %.2f' % (elo, max(upper - elo, elo - lower), nelo, nelo_error),
        los_line,
        'Games: %d, Wins: %d, Losses: %d, Draws: %d, Points: %.1f (%.2f %%)' % (
            games, wins, losses, draws, points, 100 * ratio(points, games)),
    ]

    # Fastchess's WL/DD Ratio is left out, since the Test does not count WL and DD apart
    if penta:
        lines.append('Ptnml(0-2): [%d, %d, %d, %d, %d]' % results)

    # How far the LLR has moved toward the bound it is heading for, ie "-7.9%"
    if test.test_mode == 'SPRT':
        llr      = test.currentllr
        progress = llr / test.upperllr if llr >= 0 else -llr / test.lowerllr
        lines.append('LLR: %.2f (%.1f%%) (%.2f, %.2f) [%.2f, %.2f]' % (
            llr, 100 * progress, test.lowerllr, test.upperllr, test.elolower, test.eloupper))

    return '\n'.join(lines)

def testResultColour(test):

    if test.passed:
        if test.elolower + test.eloupper < 0: return 'blue'
        return 'green'
    if test.failed:
        if test.wins >= test.losses: return 'yellow'
        return 'red'
    return ''

def sumAttributes(iterable, attribute):
    try: return sum([getattr(f, attribute) for f in iterable])
    except: return 0

def insertCommas(value):
    return '{:,}'.format(int(value))

def prettyName(name):
    if re.search('^[0-9a-fA-F]{40}$', name):
        return name[:16].upper()
    return name

def prettyDevName(test):

    # If engines are different, use the base name + branch
    if test.dev_engine != test.base_engine:
        return '[%s] %s' % (test.base_engine, test.base.name)

    # If testing different Networks, possibly use the Network name
    if test.dev.name == test.base.name and test.dev_netname != '':

        # Nets match as well, so revert back to the branch name
        if test.dev_network == test.base_network:
            return prettyName(test.dev.name)

        # Use the network's name, if we still have it saved
        try: return OpenBench.models.Network.objects.get(sha256=test.dev_network).name
        except: return test.dev_netname # File has since been deleted ?

    return prettyName(test.dev.name)

def testIdToPrettyName(test_id):
    return prettyName(OpenBench.models.Test.objects.get(id=test_id).dev.name)

def testIdToTimeControl(test_id):
    return OpenBench.models.Test.objects.get(id=test_id).dev_time_control

def cpuflagsBlock(machine, N=8):

    reported = []
    flags    = machine.info['cpu_flags']

    general_flags   = ['BMI2', 'POPCNT']
    broad_avx_flags = ['AVX2', 'AVX', 'SSE42', 'SSE41', 'SSSE3']

    for flag in general_flags:
        if flag in flags:
            reported.append(flag)
            break

    for flag in broad_avx_flags:
        if flag in flags:
            reported.append(flag)
            break

    for flag in flags:
        if flag not in general_flags and flag not in broad_avx_flags:
            reported.append(flag)

    return ' '.join(reported)

def compilerBlock(machine):
    string = ''
    for engine, info in machine.info['compilers'].items():
        string += '%-16s %-8s (%s)\n' % (engine, info[0], info[1])
    return string

def removePrefix(value, prefix):
    return value.removeprefix(prefix)

def machine_name(machine_id):
    try:
        machine = OpenBench.models.Machine.objects.get(id=machine_id)
        return machine.info['machine_name']
    except: return 'None'


register = django.template.Library()
register.filter('oneDigitPrecision', oneDigitPrecision)
register.filter('twoDigitPrecision', twoDigitPrecision)
register.filter('gitDiffLink', gitDiffLink)
register.filter('shortStatBlock', shortStatBlock)
register.filter('longStatBlock', longStatBlock)
register.filter('testResultColour', testResultColour)
register.filter('sumAttributes', sumAttributes)
register.filter('insertCommas', insertCommas)
register.filter('prettyName', prettyName)
register.filter('prettyDevName', prettyDevName)
register.filter('testIdToPrettyName', testIdToPrettyName)
register.filter('testIdToTimeControl', testIdToTimeControl)
register.filter('cpuflagsBlock', cpuflagsBlock)
register.filter('compilerBlock', compilerBlock)
register.filter('removePrefix', removePrefix)
register.filter('machine_name', machine_name)

def book_download_link(workload):
    if (book := OpenBench.models.Book.objects.filter(name=workload.book_name).first()):
        return book.source

def network_download_link(workload, branch):

    assert branch in [ 'dev', 'base' ]

    sha    = workload.dev_network if branch == 'dev' else workload.base_network
    engine = workload.dev_engine  if branch == 'dev' else workload.base_engine

    # Network could have been deleted after this workload was finished
    if (network := OpenBench.models.Network.objects.filter(sha256=sha, engine=engine).first()):
        return '/networks/%s/download/%s/' % (engine, sha)

    return '/networks/%s/' % (engine)

def workload_url(workload):

    # Might be a workload id
    if type(workload) == int:
        workload = OpenBench.models.Test.objects.get(id=workload)

    # Differentiate between Tunes, Datagen, and regular Tests
    mapping = { 'SPSA' : 'tune', 'DATAGEN' : 'datagen' }
    return '/%s/%d/' % (mapping.get(workload.test_mode, 'test'), workload.id)

def workload_pretty_name(workload):

    # Might be a workload id
    if type(workload) == int:
        workload = OpenBench.models.Test.objects.get(id=workload)

    # Convert commit sha's to just the first 16 characters
    if re.search('^[0-9a-fA-F]{40}$', workload.dev.name):
        return workload.dev.name[:16].lower()

    return workload.dev.name

def git_diff_text(workload, N=24):

    dev_name = workload.dev.name
    dev_name = dev_name[:N] + '...' if len(dev_name) > N else dev_name

    base_name = workload.base.name
    base_name = base_name[:N] + '...' if len(base_name) > N else base_name

    return '%s vs %s' % (dev_name, base_name)


def test_is_smp_odds(test):
    dev_threads  = int(OpenBench.utils.extract_option(test.dev_options , 'Threads'))
    base_threads = int(OpenBench.utils.extract_option(test.base_options, 'Threads'))
    return dev_threads != base_threads

def test_is_time_odds(test):
    return test.dev_time_control != test.base_time_control

def test_is_fischer(test):
    return 'FRC' in test.book_name.upper() or '960' in test.book_name.upper()

def sleep_state(machine):
    # working, idle, timer, stopping, finishing, asleep or waking. See OpenBench/machine_sleep.py
    return OpenBench.machine_sleep.status(machine)[0]

def sleep_status(machine):

    # The Machines pages' Status column. Times are .clockstamp spans, which base.html
    # shows as the time of day in the viewer's own time zone
    state, epoch = OpenBench.machine_sleep.status(machine)
    clock = format_html('<span class="clockstamp">{}</span>', epoch or 0)

    return {
        'working'   : 'Working',
        'idle'      : 'Idle',
        'timer'     : format_html('Sleeps at {}', clock),
        'stopping'  : 'Going to sleep',
        'finishing' : 'Sleeps after this workload',
        'asleep'    : format_html('Asleep since {}', clock),
        'waking'    : 'Waking up',
    }[state]

def arch_filter_text(test):
    # As Fishtest shows it: the filter, then the supported ISAs that it allows
    arches = OpenBench.utils.arch_filter_arches(test.arch_filter)
    return '%s  (%s)' % (test.arch_filter, ', '.join(arches))

register.filter('book_download_link', book_download_link)
register.filter('network_download_link', network_download_link)

register.filter('workload_url', workload_url)
register.filter('workload_pretty_name', workload_pretty_name)

register.filter('git_diff_text', git_diff_text)

register.filter('test_is_smp_odds'  , test_is_smp_odds  )
register.filter('test_is_time_odds' , test_is_time_odds )
register.filter('test_is_fischer'   , test_is_fischer   )
register.filter('arch_filter_text'  , arch_filter_text  )

register.filter('sleep_state' , sleep_state )
register.filter('sleep_status', sleep_status)


@register.filter
def next(iterable, index):
    try: return iterable[int(index) + 1]
    except: return None

@register.filter
def previous(iterable, index):
    try: return iterable[int(index) - 1]
    except: return None
