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

# Module serves a singular purpose, to invoke:
# >>> get_workload(Machine)
#
# Refer to: https://github.com/AndyGrant/OpenBench/wiki/Workload-Assignment

import math
import random
import re
import sys

import OpenBench.machine_sleep
import OpenBench.utils

from OpenBench.config import OPENBENCH_CONFIG
from OpenBench.models import Book, EngineConfig, Result, Test
from OpenBench.spsa_utils import spsa_workload_assignment_dict

from django.db import transaction

def get_workload(request, machine):

    # A sleeping Machine gets no Workload. The Client waits a minute, and asks again
    if OpenBench.machine_sleep.asleep_on_request(machine):
        return { 'sleep' : True }

    # Select a workload from the possible ones, if we can
    if not (test := select_workload(request, machine)):
        return {}

    # Avoid creating duplicate Result objects
    result, created = Result.objects.get_or_create(test=test, machine=machine)

    # Update the Machine's status. Only the touched columns are written back,
    # to avoid re-serializing the (large) info blob on every workload request
    machine.workload = test.id;
    machine.mnps = machine.dev_mnps = machine.base_mnps = 0.00
    machine.save(update_fields=['workload', 'mnps', 'dev_mnps', 'base_mnps', 'updated'])

    return { 'workload' : workload_to_dictionary(test, result, machine) }

def select_workload(request, machine):

    # Step 1: Refine active workloads to the candidate assignments
    candidates, has_focus = filter_valid_workloads(request, machine)
    if not candidates:
        return None

    # Step 2: Count relevant threads on each candidate test
    worker_dist, engine_freq = compute_resource_distribution(candidates, machine, has_focus)

    # The candidates are already in memory, so the winner never needs a re-fetch
    by_id = { workload.id : workload for workload in candidates }

    # Step 3: Determine the effective-throughput for each workload
    if OPENBENCH_CONFIG['balance_engine_throughputs']:
        for id, data in worker_dist.items():
            data['throughput'] = data['throughput'] / engine_freq[data['engine']]

    # Step 3b: Favour SPRTs by their LLR. Fishtest's bonus above zero, up to 1.67x at
    # LLR 2.0, and a malus below zero, down to 0.5x from LLR -1.0. The floor lets
    # failing tests still reach their lower bound
    for id, data in worker_dist.items():
        if by_id[id].test_mode == 'SPRT':
            data['throughput'] *= llr_multiplier(by_id[id].currentllr)

    # Step 3c: Favour new SPRT and GAMES tests, so that a new test gives a first read
    # quickly, even behind a long queue. 4x with no games, falling linearly to 1x at
    # 2500 games. SPSA and DATAGEN run for far longer, so a head start means nothing
    for id, data in worker_dist.items():
        if by_id[id].test_mode in ('SPRT', 'GAMES'):
            data['throughput'] *= new_test_multiplier(by_id[id].games)

    # With random_workload_assignment, skip the balancing of threads. Each Workload
    # goes to a random test. Machines differ greatly in speed, so equal threads do
    # not mean equal progress; random picks give every test the same share of every
    # Machine's time, whatever its speed. A test's weight is its throughput over the
    # length of its Workloads, so that the time, not the count of Workloads, follows
    # the throughput when the tests have different time controls or Workload sizes
    if OPENBENCH_CONFIG['random_workload_assignment']:
        choices = list(worker_dist.keys())
        weights = [data['throughput'] / workload_length(by_id[id]) for id, data in worker_dist.items()]
        return by_id[random.choices(choices, weights=weights)[0]]

    # Step 4: Compute the Resource Ratios for each of the workloads, if we were assigned
    for id, data in worker_dist.items():
        data['ratio'] = (data['threads'] + machine.info['concurrency']) / data['throughput']

    # Step 5: Compute the idealized "Fair-Ratio" once our machine is added
    min_ratio      = min(x['ratio'] for x in worker_dist.values())
    thread_sum     = sum(x['threads'] for x in worker_dist.values()) + machine.info['concurrency']
    throughput_sum = sum(x['throughput'] for x in worker_dist.values())
    fair_ratio     = thread_sum / throughput_sum

    # Step 6: Repeat the same machine, if we are still within +- 25% fairness
    if machine.workload in worker_dist.keys():
        this_ratio = worker_dist[machine.workload]['ratio']
        if min_ratio / fair_ratio > 0.75 and this_ratio / fair_ratio < 1.25:
            return by_id[machine.workload]

    # Step 7: Pick a random test, amongst those who share the min_ratio, weighted by throughput
    choices = [id for id, data in worker_dist.items() if data['ratio'] == min_ratio]
    weights = [data['throughput'] for id, data in worker_dist.items() if data['ratio'] == min_ratio]
    return by_id[random.choices(choices, weights=weights)[0]]

def llr_multiplier(llr):

    # Continuous in the LLR, so a test's share never jumps from one result to the next
    if llr >= 0:
        return (min(llr, 2.0) + 3) / 3
    return max(0.5, 1 + llr / 2)

def new_test_multiplier(games):

    # Continuous in the games, as llr_multiplier is in the LLR
    return 1 + 3 * max(0, 2500 - games) / 2500

def workload_length(workload):

    # Rough length of one Workload in seconds, for a Machine at the test's reference
    # NPS. Only the ratios between tests matter, so constant factors are left out

    # Games played one after another by each concurrent game slot of the Machine
    if workload.test_mode == 'SPSA' and workload.spsa_run.distribution_type == 'MULTIPLE':
        games = workload.workload_size
    else:
        games = 2 * workload.workload_size

    reference_nps = workload.scale_nps or 1000000

    seconds = player_seconds(workload.dev_time_control, reference_nps) \
            + player_seconds(workload.base_time_control, reference_nps)

    return max(games * seconds, 0.001)

def player_seconds(time_control, reference_nps):

    # Seconds of thinking by one player in an average game. Games average 153 plies,
    # 38 moves for each of the four players, in the PGNs of 5263 Client games
    moves = 38

    TimeControl = OpenBench.utils.TimeControl
    control     = TimeControl.control_type(time_control)

    if control == TimeControl.FIXED_NODES:
        return moves * int(time_control.split('=')[1]) / reference_nps

    if control == TimeControl.FIXED_TIME:
        return moves * int(time_control.split('=')[1]) / 1000

    if control == TimeControl.FIXED_DEPTH:
        return moves * 0.1 # A guess, since the time per depth depends on the engine

    # X/Y+Z gives Y seconds every X moves, Y+Z gives Y seconds once
    period, _, clock = time_control.rpartition('/')
    base, _, inc     = clock.partition('+')
    periods          = moves / int(period) if period else 1

    return periods * float(base) + moves * float(inc or 0)

def filter_valid_workloads(request, machine):

    # The ordering of get_active_tests() is for the GUI. It costs a sort that we
    # do not need, since the priority refinement below is done in Python anyway
    workloads = OpenBench.utils.get_active_tests().order_by()

    # Skip engines that the Machine cannot handle. Expressed as a whitelist, so
    # the query carries two IN() clauses instead of one NOT for every engine
    supported = machine.info['supported']
    workloads = workloads.filter(dev_engine__in=supported, base_engine__in=supported)

    # Skip every engine but our own, for --only machines
    if only := machine.info.get('only', []):
        workloads = workloads.filter(dev_engine__in=only)

    # Skip workloads that are blacklisted on the machine
    if blacklisted := request.POST.getlist('blacklist'):
        workloads = workloads.exclude(id__in=blacklisted)

    # Skip workloads with unmet Syzygy requirements
    if unmet := ['%d-MAN' % (K) for K in range(machine.info['syzygy_max'] + 1, 10)]:
        workloads = workloads.exclude(syzygy_adj__in=unmet)
        workloads = workloads.exclude(syzygy_wdl__in=unmet)

    # Skip any workload using, or measuring, Time, for --noisy workers
    if machine.info.get('noisy'):
        workloads = [x for x in workloads if not OpenBench.utils.workload_uses_time_based_tc(x)]

    # Skip workloads whose Arch Filter does not allow this Machine's ISA
    isa_name  = machine.info.get('isa_name', '')
    workloads = [x for x in workloads if OpenBench.utils.arch_filter_matches(x.arch_filter, isa_name)]

    # Skip workloads that exclude this Machine's CPU
    cpu_name  = machine.info.get('cpu_name', '')
    workloads = [x for x in workloads if not OpenBench.utils.cpu_excluded(x.cpu_exclude, cpu_name)]

    # Skip workloads that we have insufficient threads to play
    options = [x for x in workloads if valid_hardware_assignment(x, machine)]

    # Possible that no work exists for the machine
    if not options:
        return [], False

    # Refine to workloads of the highest priority
    priorities = [x.priority for x in options]
    candidates = [x for x in options if x.priority == max(priorities)]

    # Refine to workloads that match our focus, if applicable
    focuses    = machine_focuses(machine)
    has_focus  = any(x.dev_engine in focuses for x in candidates)

    if has_focus:
        candidates = list(filter(lambda x: x.dev_engine in focuses, candidates))

    return candidates, has_focus

def machine_focuses(machine):

    # --only is a hard restriction, whereas --focus is merely a preference.
    # A Machine using --only is at least as dedicated as one using --focus,
    # therefore --only implies --focus for the purposes of the assignment

    return machine.info.get('only', []) + machine.info.get('focus', [])

def valid_hardware_assignment(workload, machine):

    # Extract thread requirements from the workload itself
    dev_threads  = int(OpenBench.utils.extract_option(workload.dev_options,  'Threads'))
    base_threads = int(OpenBench.utils.extract_option(workload.base_options, 'Threads'))

    # Extract the information from our machine
    threads      = machine.info['concurrency']
    hyperthreads = machine.info['physical_cores'] < threads

    # For core-odds tests, disable hyperthreads, by halving the thread count
    if hyperthreads and dev_threads != base_threads:
        threads = threads // 2

    # SPSA plays a pair at a time, not a game at a time
    is_spsa = workload.test_mode == 'SPSA'

    # Refuse if there are not enough threads for the test
    if (1 + is_spsa) * max(dev_threads, base_threads) > threads:
        return False

    # All Criteria have been met
    return True

def compute_resource_distribution(workloads, machine, has_focus):

    # Return a thread count, and engine name for each workload, as well as the throughput.
    # The throughput may be scaled down later, due to balance_engine_throughputs

    worker_dist = {
        workload.id : { 'threads' : 0, 'engine' : workload.dev_engine, 'throughput' : workload.throughput }
            for workload in workloads
    }

    # Ignore our own machine;
    # Ignore machines working on non-candidates;
    # Ignore focus-assigned and only-assigned machines when has_focus is false

    # The first two are done in the database, so that we never pay to deserialize
    # the info blob of a machine that cannot contribute to any of the candidates

    others = OpenBench.utils.getRecentMachines() \
        .filter(workload__in=list(worker_dist.keys())).exclude(id=machine.id)

    for x in others:
        if has_focus or worker_dist[x.workload]['engine'] not in machine_focuses(x):
            worker_dist[x.workload]['threads'] += x.info['concurrency']

    # Count of tests that exist for a particular dev_engine

    engine_freq = {}
    for workload in workloads:
        engine_freq[workload.dev_engine] = engine_freq.get(workload.dev_engine, 0) + 1

    return worker_dist, engine_freq

def workload_to_dictionary(test, result, machine):

    workload = {}

    workload['result'] = {
        'id'  : result.id,
    }

    workload['test'] = {
        'id'            : test.id,
        'type'          : test.test_mode,
        'syzygy_wdl'    : test.syzygy_wdl,
        'syzygy_adj'    : test.syzygy_adj,
        'win_adj'       : test.win_adj,
        'draw_adj'      : test.draw_adj,
        'workload_size' : test.workload_size,
        'upload_pgns'   : test.upload_pgns,
        'genfens_args'  : test.genfens_args,
        'play_reverses' : test.play_reverses,
        'scale_method'  : test.scale_method,
        'scale_nps'     : test.scale_nps,
        'variant'       : test.variant,
        'scaled'        : test.scaled,
    }

    # Variant tests are played by the runner in Config/config.json, ie a pinned fastchess
    if test.variant:
        workload['runner'] = OPENBENCH_CONFIG['variants'][test.variant]['runner']

    # Book could have been deleted after this workload was created
    book = Book.objects.filter(name=test.book_name).first()

    workload['test']['book'] = {
        'name'   : test.book_name,
        'sha'    : book.sha    if book else None,
        'source' : book.source if book else None,
    }

    # Looked up by name without regard for the enabled flag, so that disabling
    # an Engine does not strand the Workloads already running against it
    dev_config  = EngineConfig.objects.get(name=test.dev_engine)
    base_config = EngineConfig.objects.get(name=test.base_engine)

    workload['test']['dev'] = {
        'id'           : test.dev.id,
        'name'         : test.dev.name,
        'source'       : test.dev.source,
        'sha'          : test.dev.sha,
        'bench'        : test.dev.bench,
        'engine'       : test.dev_engine,
        'options'      : test.dev_options,
        'network'      : test.dev_network,
        'netname'      : test.dev_netname,
        'time_control' : test.dev_time_control,
        'build'        : dev_config.build(),
        'private'      : dev_config.private,
    }

    workload['test']['base'] = {
        'id'           : test.base.id,
        'name'         : test.base.name,
        'source'       : test.base.source,
        'sha'          : test.base.sha,
        'bench'        : test.base.bench,
        'engine'       : test.base_engine,
        'options'      : test.base_options,
        'network'      : test.base_network,
        'netname'      : test.base_netname,
        'time_control' : test.base_time_control,
        'build'        : base_config.build(),
        'private'      : base_config.private,
    }

    workload['distribution']   = game_distribution(test, machine)
    workload['spsa']           = spsa_workload_assignment_dict(test, workload['distribution']['runner-count'])
    workload['reporting_type'] = test.spsa_run.reporting_type if test.test_mode == 'SPSA' else ''

    with transaction.atomic():

        test = Test.objects.select_for_update().get(id=test.id)
        workload['test']['book_seed' ] = test.id
        workload['test']['book_index'] = test.book_index

        runner_cnt    = workload['distribution']['runner-count']
        pairs_per_cnt = workload['distribution']['rounds-per-runner'] // 2
        per_opening   = 2 if (test.test_mode == 'DATAGEN' and not test.play_reverses) else 1

        # FFA: one opening per group of 4 games
        if 'groups-per-runner' in workload['distribution']:
            test.book_index += runner_cnt * workload['distribution']['groups-per-runner']
        else:
            test.book_index += runner_cnt * pairs_per_cnt * per_opening

        if test.test_mode == 'DATAGEN':
            workload['test']['genfens_seeds'] = [
                random.randint(0, 2**31 - 1) for x in range(machine.info['concurrency'])]

        # Only book_index changed. Avoid holding the lock for longer than needed
        test.save(update_fields=['book_index', 'updated'])

    return workload

def extract_option(options, option):

    if (match := re.search('(?<=%s=")[^"]*' % (option), options)):
        return match.group()

    if (match := re.search('(?<=%s=\')[^\']*' % (option), options)):
        return match.group()

    if (match := re.search('(?<=%s=)[^ ]*' % (option), options)):
        return match.group()

def game_distribution(test, machine):

    dev_threads  = int(extract_option(test.dev_options, 'Threads'))
    base_threads = int(extract_option(test.base_options, 'Threads'))

    worker_threads = machine.info['concurrency']
    worker_sockets = machine.info['sockets']

    # For core-odds tests, disable hyperthreads, by halving the thread count
    if machine.info['physical_cores'] < worker_threads and dev_threads != base_threads:
        worker_threads = worker_threads // 2

    # Ignore sockets for concurrent match runners, when playing with more than one thread
    if max(dev_threads, base_threads) > 1:
        worker_sockets = 1

    # Max possible concurrent engine games, per copy of match runner
    max_concurrency = (worker_threads // worker_sockets) // max(dev_threads, base_threads)

    # Number of params being evaluated at a single time, if doing SPSA in SINGLE mode
    spsa_count = (worker_threads // max(dev_threads, base_threads)) // 2

    # SPSA is treated specially, if we are distributing many parameter sets at once
    is_multiple_spsa = test.test_mode == 'SPSA' and test.spsa_run.distribution_type == 'MULTIPLE'

    distribution = {
        'runner-count'      : spsa_count if is_multiple_spsa else worker_sockets,
        'concurrency-per'   : 2 if is_multiple_spsa else max_concurrency,
        'rounds-per-runner' : 2 * test.workload_size * (1 if is_multiple_spsa else max_concurrency),
    }

    # FFA tests: each concurrent game slot plays workload_size groups of 4 games. Only one of a
    # game's 4 engines searches at a time, so a slot needs one thread
    if test.ffa and test.test_mode in ('SPRT', 'GAMES'):
        distribution['groups-per-runner'] = test.workload_size * max_concurrency

    return distribution
