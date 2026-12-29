# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #
#                                                                           #
#   OpenBench is a chess engine testing framework by Andrew Grant.          #
#   <https://github.com/AndyGrant/OpenBench>  <andrew@grantnet.us>          #
#                                                                           #
#   OpenBench is free software: you can redistribute it and/or modify       #
#   it under the terms of the GNU General Public License as published by    #
#   the Free Software Foundation, either version 3 of the License, or       #
#   (at your option) any later version.                                     #
#                                                                           #
#   OpenBench is distributed in the hope that it will be useful,            #
#   but WITHOUT ANY WARRANTY; without even the implied warranty of          #
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the           #
#   GNU General Public License for more details.                            #
#                                                                           #
#   You should have received a copy of the GNU General Public License       #
#   along with this program.  If not, see <http://www.gnu.org/licenses/>.   #
#                                                                           #
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #

import argparse
import bz2
import collections
import concurrent.futures
import cpuinfo
import hashlib
import importlib
import json
import multiprocessing
import os
import platform
import psutil
import queue
import re
import requests
import shlex
import shutil
import sys
import tempfile
import threading
import time
import traceback
import uuid
import zipfile

from subprocess import PIPE, Popen, call, STDOUT
from concurrent.futures import ThreadPoolExecutor

## Local imports must only use "import x", never "from x import ..."
## Local imports must also be done in reload_local_imports()

import battery
import bench
import datagen
import datagen_upload
import isa_detector
import utils

## Local imports from client are an exception

from client import BadVersionException
from client import try_forever

## Basic configuration of the Client. These timeouts can be changed at will

CLIENT_VERSION   = 77 # Client version to send to the Server
TIMEOUT_HTTP     = 30 # Timeout in seconds for HTTP requests
TIMEOUT_ERROR    = 60 # Timeout in seconds when any errors are thrown
TIMEOUT_WORKLOAD = 60 # Timeout in seconds between workload requests
BLACKLIST_TIME   = 3 * 60 * 60 # Seconds before a blacklisted Workload is retried
REPORT_INTERVAL  = 30 # Seconds between reports to the Server
RATING_INTERVAL  = 10 # Game pairs between printing the Test's results, as in Fastchess

IS_WINDOWS = platform.system() == 'Windows' # Don't touch this
IS_LINUX   = platform.system() != 'Windows' # Don't touch this


class Configuration:

    ## Handles configuring the worker with the server. This means collecting
    ## information about the system, as well as holding any of the command line
    ## arguments provided. Lastly, a Configuration() object holds the Workload

    def __init__(self, args):

        # Basic init of every piece of System specific information
        self.compilers      = {}
        self.git_tokens     = {}
        self.cpu_flags      = []
        self.cpu_name       = ''
        self.isa_name       = ''
        self.os_name        = platform.system()
        self.os_ver         = platform.release()
        self.python_ver     = platform.python_version()
        self.mac_address    = hex(uuid.getnode()).upper()[2:]
        self.logical_cores  = psutil.cpu_count(logical=True)
        self.physical_cores = psutil.cpu_count(logical=False)
        self.ram_total_mb   = psutil.virtual_memory().total // (1024 ** 2)
        self.machine_name   = 'None'
        self.machine_id     = 'None'
        self.secret_token   = 'None'
        self.syzygy_max     = 0 # 4PC has no tablebases, but the Server expects a value
        self.blacklist      = {} # Workload id -> time it was blacklisted
        self.device_id      = read_device_id() # Same for every session run from this folder
        self.asleep         = False # Put to sleep on the Machines page, until woken there

        self.process_args(args)   # Rest of the command line settings
        self.check_requirements() # Checks for Make, g++ or clang++, and match.py
        self.init_client()        # Create folder structure
        self.validate_setup()     # Check the threads and sockets values provided

    def process_args(self, args):

        # Extract all of the options
        self.username    = args.username
        self.password    = args.password
        self.server      = args.server
        self.threads     = int(args.threads) if args.threads != 'auto' else self.physical_cores
        self.sockets     = int(args.nsockets)
        self.identity    = args.identity if args.identity else 'None'
        self.fleet       = args.fleet    if args.fleet    else False
        self.noisy       = args.noisy    if args.noisy    else False
        self.focus       = args.focus    if args.focus    else []
        self.only        = args.only     if args.only     else []
        self.cli_options = args.cli_options

    def check_requirements(self):

        # Windows builds use MSYS2's make and compilers, when installed
        if IS_WINDOWS:
            add_msys2_to_path()

        # Verify that we have make installed
        print('\nLooking for Make... [v%s]' % locate_utility('make'))

        # Look for either g++ or clang++
        gcc_ver       = locate_utility('g++', force_exit=False, report_error=False)
        clang_ver     = locate_utility('clang++', force_exit=False, report_error=False)
        self.cxx_comp = 'g++' if gcc_ver else 'clang++' if clang_ver else None

        # Cannot build engines nor observe CPU flags
        if not self.cxx_comp:
            print ('[Error] Unable to locate C++ Compiler (g++ or clang++)')
            sys.exit()

        print('Looking for C++ Compiler... [%s v%s]' % (self.cxx_comp, gcc_ver or clang_ver))

        # The 4pc_arena match runner ships with the Client, as match.py
        runner_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'match.py')
        if not os.path.isfile(runner_path):
            print ('[Error] Unable to locate the match runner (%s)' % (runner_path))
            sys.exit()

        # Identify the exact match runner by its contents, for the Server's records.
        # Line endings are ignored, as Windows checkouts may convert them
        with open(runner_path, 'rb') as fin:
            content = fin.read().replace(b'\r\n', b'\n')
            self.runner_ver = '4pc_arena match.py %s' % (hashlib.sha256(content).hexdigest()[:8])
        print('Looking for Match Runner... [%s]' % (self.runner_ver))

    def init_client(self):

        # Use Client.py's path as the base pathway
        os.chdir(os.path.dirname(os.path.abspath(__file__)))

        # Ensure the folder structure for ease of coding
        for folder in ['PGNs', 'Engines', 'Networks', 'Books', 'Datagen', 'Runners']:
            if not os.path.isdir(folder):
                os.mkdir(folder)

    def validate_setup(self):

        assert self.threads >= self.sockets
        assert self.threads % self.sockets == 0
        assert min(self.threads, self.sockets) >= 1

    def scan_for_compilers(self, data):

        print ('\nScanning for Compilers...')

        # For each engine, attempt to find a valid compiler
        for engine, build_info in data.items():

            # Try to find at least one working compiler
            for compiler in build_info['compilers']:

                # Compilers may require a specific version
                if '>=' in compiler:
                    compiler, version = compiler.split('>=')
                    version = tuple(map(int, version.split('.')))
                else: version = (0, 0, 0)

                # Try to confirm this compiler is present, and new enough
                try:
                    match = get_version(compiler)
                    if tuple(map(int, match.split('.'))) >= version:
                        print('%-16s | %-8s (%s)' % (engine, compiler, match))
                        self.compilers[engine] = (compiler, match)
                        break
                except: continue # Unable to execute compiler

            # Report missing engines in case the User is not expecting it
            if engine not in self.compilers:
                print('%-16s | Missing %s' % (engine, data[engine]['compilers']))

    def scan_for_private_tokens(self, data):

        print ('\nScanning for Private Tokens...')

        # For each engine, attempt to find a valid compiler
        for engine, build_info in data.items():

            # Public engines don't need access tokens
            if not build_info['private']: continue

            # Private engines expect a credentials.engine file for the main repo
            has_token = os.path.exists(utils.credentials_name(engine))
            print('%-16s | %s' % (engine, ['Missing', 'Found'][has_token]))
            if has_token: self.git_tokens[engine] = True

    def scan_for_cpu_flags(self, data):

        print('\nScanning for CPU Flags...')

        # Get all flags, and for sanity uppercase them
        info   = cpuinfo.get_cpu_info()
        actual = [x.replace("_", "").replace(".", "").upper() for x in info.get('flags', [])]

        # Set the CPU name which has to be done via global
        self.cpu_name = info.get('brand_raw', info.get('brand', 'Unknown'))

        # Name every core type of a big.LITTLE CPU, e.g. "Cortex-A520 + Cortex-A720"
        if len(names := cpu_core_names()) > 1:
            self.cpu_name = ' + '.join(names)

        # This should cover virtually all compiler flags that we would care about
        desired  = ['POPCNT', 'BMI2']
        desired += ['SSSE3', 'SSE41', 'SSE42', 'SSE4A', 'AVX', 'AVX2', 'FMA']
        desired += ['AVX512VNNI', 'AVX512BW', 'AVX512DQ', 'AVX512F']

        # Add any custom flags from the OpenBench configs, just in case we missed one
        requested = set(sum([info['cpuflags'] for engine, info in data.items()], []))
        for flag in [x for x in requested if x not in desired]: desired.append(flag)
        self.cpu_flags = [x for x in desired if x in actual]

        # Report the results of our search, including any "missing flags
        print ('Found   |', ' '.join(self.cpu_flags))
        print ('Missing |', ' '.join([x for x in desired if x not in actual]))

    def determine_isa(self):

        print('\nDetermining ISA...')

        # Match the machine to a Stockfish-style ISA using our C++ compiler
        self.isa_name = isa_detector.detect_isa(self.cxx_comp)
        print('Found   | %s' % (self.isa_name))

class ServerReporter:

    ## Handles reporting things to the server, which are not intended to send a great
    ## deal of information back. Reports to the server can hit various endpoints, with
    ## differing payloads. Payloads must always include the machine id, and secret token

    @staticmethod
    def report(config, endpoint, payload, files=None):

        payload['machine_id'] = config.machine_id
        payload['secret']     = config.secret_token

        if endpoint in ('clientSubmitResults', 'clientHeartbeat'):
            payload.update(battery.report())

        target   = utils.url_join(config.server, endpoint)
        response = requests.post(target, data=payload, files=files, timeout=TIMEOUT_HTTP)

        # Check for a json repsone, to look for Client Version Errors
        try: as_json = response.json()
        except: return response

        # Throw all the way back to the client.py
        if 'Bad Client Version' in as_json.get('error', ''):
            print('\n[Note] %s' % (as_json['error']))
            raise BadVersionException()

        # Some fatal error, forcing us out of the Workload
        if 'error' in as_json:
            raise utils.OpenBenchFatalWorkerException(as_json['error'])

        return response

    @staticmethod
    def report_nps(config, dev_nps, base_nps):

        payload = {
            'nps'      : (dev_nps + base_nps) // 2,
            'dev_nps'  : int(dev_nps),
            'base_nps' : int(base_nps),
        }

        return ServerReporter.report(config, 'clientSubmitNPS', payload)

    @staticmethod
    def report_build_fail(config, branch, output):

        branch_name = config.workload['test'][branch]['name']
        engine_name = config.workload['test'][branch]['engine']
        final_name  = '[%s] %s' % (engine_name, branch_name)

        payload = {
            'test_id'    : config.workload['test']['id'],
            'error'      : '%s build failed' % (final_name),
            'logs'       : output,
        }

        return ServerReporter.report(config, 'clientSubmitError', payload)

    @staticmethod
    def report_engine_error(config, error, pgn=None):

        payload = {
            'test_id'    : config.workload['test']['id'],
            'error'      : error,
            'logs'       : pgn,
        }

        return ServerReporter.report(config, 'clientSubmitError', payload)

    @staticmethod
    def report_bad_bench(config, error):

        payload = {
            'test_id'    : config.workload['test']['id'],
            'error'      : error,
        }

        return ServerReporter.report(config, 'clientBenchError', payload)

    @staticmethod
    def report_results(config, batches):

        payload = {

            'test_id'      : config.workload['test']['id'],
            'result_id'    : config.workload['result']['id'],

            'trinomial'    : [0, 0, 0],       # LDW
            'pentanomial'  : [0, 0, 0, 0, 0], # LL DL DD DW WW

            'crashes'      : 0, # " disconnect" or "connection stalls"
            'timelosses'   : 0, # " loses on time "
            'illegals'     : 0, # " illegal move "

            'spsa_delta'   : '', # JSON dump of the delta vector for SPSA, otherwise empty
        }

        for batch in batches:
            payload['trinomial'  ]  = [x+y for x,y in zip(payload['trinomial'  ], batch['trinomial'  ])]
            payload['pentanomial']  = [x+y for x,y in zip(payload['pentanomial'], batch['pentanomial'])]
            payload['crashes'    ] += batch['crashes'   ]
            payload['timelosses' ] += batch['timelosses']
            payload['illegals'   ] += batch['illegals'  ]

        # Collapse into a JSON friendly format for Django
        payload['trinomial'  ] = ' '.join(map(str, payload['trinomial'  ]))
        payload['pentanomial'] = ' '.join(map(str, payload['pentanomial']))

        # FFA: "groups sum sumsq p1 p2 p3 p4", summed over the finished groups
        if any('ffa' in batch for batch in batches):
            ffa = [0, 0.0, 0.0, 0, 0, 0, 0]
            for batch in batches:
                ffa = [x + y for x, y in zip(ffa, batch.get('ffa', [0] * 7))]
            payload['ffa'] = '%d %r %r %d %d %d %d' % tuple(ffa)

        if config.workload['test']['type'] == 'SPSA':

            # Server expects a delta vector, already ordered by Parameter index
            ordered_parameters = sorted(config.workload['spsa'].items(), key=lambda kv: kv[1]['index'])
            ordered_delta = [0] * len(ordered_parameters)

            for batch in batches:

                # Pairs can be added one at a time, or in bulk
                result = batch['trinomial'][2] - batch['trinomial'][0]

                for index, (name, param) in enumerate(ordered_parameters):
                    delta = param['r'] * param['c'] * result * param['flip'][batch['runner_idx']]
                    ordered_delta[index] = ordered_delta[index] + delta

            payload['spsa_delta'] = json.dumps(ordered_delta)

        return ServerReporter.report(config, 'clientSubmitResults', payload)

    @staticmethod
    def report_heartbeat(config):

        payload = {
            'test_id' : config.workload['test']['id']
        }

        return ServerReporter.report(config, 'clientHeartbeat', payload)

    @staticmethod
    def report_nps_stats(config, stats):

        payload = {
            'test_id'          : config.workload['test']['id'],
            'result_id'        : config.workload['result']['id'],
            'dev_nodes'        : int(stats['dev' ]['nodes'      ]),
            'dev_time'         : int(stats['dev' ]['time'       ]),
            'dev_time_scaled'  : int(stats['dev' ]['time_scaled']),
            'base_nodes'       : int(stats['base']['nodes'      ]),
            'base_time'        : int(stats['base']['time'       ]),
            'base_time_scaled' : int(stats['base']['time_scaled']),
        }

        return ServerReporter.report(config, 'clientSubmitNPSStats', payload)

    @staticmethod
    def report_pgn(config, compressed_pgn_text):

        payload = {
            'test_id'      : config.workload['test']['id'],
            'result_id'    : config.workload['result']['id'],
            'book_index'   : config.workload['test']['book_index'],
            'Content-Type' : 'application/octet-stream',
        }

        files = {
            'file' : ('games.pgn', compressed_pgn_text)
        }

        return ServerReporter.report(config, 'clientSubmitPGN', payload, files)

class MatchRunner:

    ## Handles building the list of arguments that need to be passed to the match
    ## runner, 4pc_arena's match.py, in order to launch a set of games. Operates on
    ## the Configuration, and a small number of secondary arguments that are not housed
    ## in the Configuration. Also reads back the records that match.py writes per game

    # Fastchess style lines from match.py, ie "Finished game 3 (A vs B): 1-0 {max_plies}"
    FINISHED_GAME = re.compile(r'^Finished game (\d+) \(.*\): (1-0|0-1|1/2-1/2) \{(.*)\}$')

    # match.py's own running totals only cover this workload's games, so they are hidden in
    # favour of one line per finished Pair, and the whole Test's totals from the Server
    QUIET_LINE = re.compile(r"^(\[\d+/\d+\] |Match (complete|stopped): \d+/\d+ games$|"
        r"Engine [12] \(.*\): \d+ wins$|Draws: \d+$|Score: |Elo: .* from Engine 1's perspective$|"
        r"Results, percentage, and Elo are from|Press Ctrl\+C to stop)")

    # match.py's --out writes these alongside the records, which the Client never uses
    RECORD_SIDECARS = ['.meta.json', '.schedule.jsonl', '.summary.json']

    @staticmethod
    def executable(config):
        # Unbuffered, so that each finished game is seen as soon as it is played
        return [sys.executable, '-u', 'match.py']

    @staticmethod
    def concurrency_settings(config):

        # match.py plays every opening twice, swapping which engine is Red/Yellow
        return [
            '--workers', str(config.workload['distribution']['concurrency-per']),
            '--pairs'  , str(config.workload['distribution']['rounds-per-runner'] // 2),
        ]

    @staticmethod
    def book_settings(config, runner_idx):

        book_name = config.workload['test']['book']['name']

        if book_name.upper() == 'NONE':
            return []

        # Start position is determined partially by runner index. match.py walks
        # one seeded shuffle of the book, so disjoint starts use disjoint openings
        pairs = config.workload['distribution']['rounds-per-runner'] // 2
        start = config.workload['test']['book_index'] + runner_idx * pairs

        return [
            '--fens'      , os.path.join('Books', book_name),
            '--fens-start', str(start),
            '--seed'      , str(config.workload['test']['book_seed']),
        ]

    @staticmethod
    def engine_settings(config, command, branch, runner_idx):

        # Dev is always Engine 1, and Base is always Engine 2
        index   = { 'dev' : 1, 'base' : 2 }[branch]
        options = config.workload['test'][branch]['options']

        # Add any of the custom SPSA settings
        if config.workload['test']['type'] == 'SPSA':
            for param, data in config.workload['spsa'].items():
                options += ' %s=%s' % (param, str(data[branch][runner_idx]))

        flags = ['--engine%d' % (index), os.path.join('Engines', command)]

        # Threads and Hash have dedicated flags, everything else is a UCI option
        for name, value in re.findall(r'(\S+?)=("[^"]*"|\'[^\']*\'|\S*)', options):
            value = value.strip('"\'')
            if name == 'Threads':
                flags += ['--threads%d' % (index), value]
            elif name == 'Hash':
                flags += ['--hash%d' % (index), value]
            else:
                flags += ['--engine%d-option' % (index), '%s=%s' % (name, value)]

        return flags

    @staticmethod
    def time_control_settings(config, scale_factor):

        dev  = scale_time_control(config.workload, scale_factor, 'dev')
        base = scale_time_control(config.workload, scale_factor, 'base')

        if base == dev:
            return dev

        # Time or node odds: Base is Engine 2, and gets its own limits. The Server
        # only accepts odds between time controls of the same kind
        if base[0] != dev[0]:
            raise utils.OpenBenchFatalWorkerException('Dev and Base time controls differ in kind')

        if dev[0] == '--tc':
            return dev + ['--tc2', base[1], '--inc2', base[3]]

        return dev + ['--limit2', base[1]]

    @staticmethod
    def resignation_settings(config):
        test = config.workload['test']
        if test['type'] not in ('SPRT', 'GAMES') or test['win_adj'] == 'None':
            return []

        # The Teams runner takes the score first and counts moves per team.
        rule = re.fullmatch(r'movecount=([1-9]\d*) score=([1-9]\d*)', test['win_adj'])
        if not rule:
            raise utils.OpenBenchFatalWorkerException('Invalid Teams win adjudication setting')
        return ['--resign', rule[2], rule[1]]

    @staticmethod
    def output_settings(config, timestamp, runner_idx):

        return [
            '--pgn4', MatchRunner.pgn_name(config, timestamp, runner_idx),
            '--out' , MatchRunner.record_name(config, timestamp, runner_idx),
            '--fresh',
        ]

    @staticmethod
    def update_results(results, line):

        # Given any game #, find the other in the pair
        def game_to_pair(g):
            return (g, g+1) if g % 2 else (g-1, g)

        # Find the Pentanomial index given a game pair
        def pair_to_penta(r1, r2):
            lookup = { '0-1' : 0, '1/2-1/2' : 1, '1-0' : 2 }
            return lookup[r1] + 2 - lookup[r2]

        # Find the Trinomial indices, from our POV, for a give game pair
        def pair_to_trinomial(r1, r2):
            lookup = { '0-1' : 0, '1/2-1/2' : 1, '1-0' : 2 }
            return lookup[r1], 2 - lookup[r2]

        # Extract the game #, result str, and termination from the line
        if not (match := MatchRunner.FINISHED_GAME.match(line)):
            return

        game, result, reason = int(match.group(1)), match.group(2), match.group(3)

        # Parse for errors resulting in adjudication, using match.py's terminations
        results['crashes'   ] += reason.endswith('_timeout') or reason == 'runner_error'
        results['timelosses'] += reason.endswith('_time_loss')
        results['illegals'  ] += reason.endswith('_illegal_move')

        # Save the game result
        results['games'][game] = (result, reason)

        # Check to see if the Pair has finished
        first, second = game_to_pair(game)
        if first not in results['games'] or second not in results['games']:
            return

        # Get the indices for the Pentanomial, and the two for Trinomial
        (r1, reason1), (r2, reason2) = results['games'].pop(first), results['games'].pop(second)
        p = pair_to_penta(r1, r2)
        t1, t2 = pair_to_trinomial(r1, r2)

        # Update everything
        results['trinomial'  ][t1] += 1
        results['trinomial'  ][t2] += 1
        results['pentanomial'][p ] += 1

        # Return the Pair's number and a description, for the Worker's output
        return (first + 1) // 2, MatchRunner.describe_pair((t1, reason1), (t2, reason2))

    @staticmethod
    def describe_pair(game1, game2):

        # Outcomes are from Dev's perspective, with Dev as Engine 1 and Base as Engine 2.
        # Example: "Dev Win (+1) [G1: Win, G2: Draw]"
        verdicts = ['Dev Double Loss (-2)', 'Dev Loss (-1)', 'Tie (=0)', 'Dev Win (+1)', 'Dev Double Win (+2)']
        outcomes = ['Loss', 'Draw', 'Win']
        branches = { 'engine1' : 'dev', 'engine2' : 'base' }

        def outcome(label, game):
            outcome, reason = game
            text = '%s: %s' % (label, outcomes[outcome])

            # Point out the unusual endings, ie "G2: Loss, dev time loss"
            for prefix, branch in branches.items():
                if reason.startswith(prefix + '_'):
                    text += ', %s %s' % (branch, reason[len(prefix) + 1:].replace('_', ' '))
            if reason == 'runner_error':
                text += ', runner error'
            return text

        return '%s [%s, %s]' % (verdicts[game1[0] + game2[0]], outcome('G1', game1), outcome('G2', game2))

    @staticmethod
    def kill_everything(runners, dev_process, base_process):

        # Kill each match runner along with the engines it launched. Exited runners
        # are skipped, so that a recycled pid can never be mistaken for one of ours
        for runner in runners:
            if runner.poll() is None:
                kill_process_tree(runner.pid)

        # Catch any engines that were somehow orphaned
        utils.kill_process_by_name(dev_process)
        utils.kill_process_by_name(base_process)

    @staticmethod
    def pgn_name(config, timestamp, runner_idx):

        test_id   = int(config.workload['test']['id'])
        result_id = int(config.workload['result']['id'])

        # Format: <Test>-<Result>-<Time>-<Index>.pgn4
        return 'PGNs/%d.%d.%d.%d.pgn4' % (test_id, result_id, timestamp, runner_idx)

    @staticmethod
    def record_name(config, timestamp, runner_idx):

        test_id   = int(config.workload['test']['id'])
        result_id = int(config.workload['result']['id'])

        # Format: <Test>-<Result>-<Time>-<Index>.jsonl
        return 'PGNs/%d.%d.%d.%d.jsonl' % (test_id, result_id, timestamp, runner_idx)

    @staticmethod
    def read_records(config, timestamp, runner_idx):

        # One JSON record per finished game. A runner that failed early may have none
        fname = MatchRunner.record_name(config, timestamp, runner_idx)
        if not os.path.isfile(fname):
            return []

        with open(fname, encoding='utf-8') as fin:
            return [json.loads(line) for line in fin if line.strip()]

    @staticmethod
    def delete_record_sidecars(config, timestamp, runner_idx):

        # The metadata sidecar alone holds a copy of the entire book, so these
        # are deleted immediately, rather than waiting on cleanup_client()
        fname = MatchRunner.record_name(config, timestamp, runner_idx)
        for suffix in MatchRunner.RECORD_SIDECARS:
            if os.path.isfile(fname + suffix):
                os.remove(fname + suffix)

    @staticmethod
    def get_error_reason(config, record):

        # Engine 1 is always Dev, and Engine 2 is always Base
        termination = str(record.get('termination', ''))
        branch      = 'dev' if termination.startswith('engine1_') else 'base'
        engine      = config.workload['test'][branch]['engine']
        branch_name = config.workload['test'][branch]['name']

        if termination.endswith('_timeout'):
            return 'Stalled: [%s] %s' % (engine, branch_name)

        if termination.endswith('_illegal_move'):
            return 'Illegal Move: [%s] %s' % (engine, branch_name)

    @staticmethod
    def pretty_format(record):

        # Everything needed to replay the game, without the per-move search info
        keys = ['game_id', 'engine_names', 'engine1_team', 'result', 'termination',
                'illegal_move', 'reported_by', 'position_error', 'fen', 'moves']
        return json.dumps({ key : record[key] for key in keys if key in record }, indent=4)

    @staticmethod
    def collect_nps_stats(records, scale_factor):

        stats = {
            'dev' : { 'nodes': 0, 'time': 0, 'time_scaled': 0 },
            'base': { 'nodes': 0, 'time': 0, 'time_scaled': 0 },
        }

        # Each search notes which engine made it, with Engine 1 always being Dev
        for record in records:
            for search in record.get('searches', []):
                if 'nodes' in search and 'elapsed_ms' in search:
                    branch = 'dev' if search.get('engine') == 1 else 'base'
                    stats[branch]['nodes']       += search['nodes']
                    stats[branch]['time']        += search['elapsed_ms']
                    stats[branch]['time_scaled'] += search['elapsed_ms'] / scale_factor

        return stats

    @staticmethod
    def compress_pgn_files(file_names):

        # PGN4 has no per-move comments to strip, so COMPACT and VERBOSE match
        compressed_text = []
        for fname in file_names:
            if os.path.isfile(fname):
                print ('Compressing %s...' % fname)
                with open(fname, encoding='utf-8') as fin:
                    compressed_text.append(fin.read())

        return bz2.compress(''.join(compressed_text).encode('utf-8'))

class FfaRunner:

    ## 4-player free-for-all tests, played by ffa_match.py (the 4PC FFA engine's tools/ffa_match.py).
    ## The Server marks them with 'groups-per-runner'. A group is 4 games from one opening, Dev in each
    ## seat once against 3 copies of Base; its pairwise placement score is one sample for the GSPRT.

    # ffa_match.py --group-lines, ie "Finished group 7: score 0.583333 pairs 6 2 4 places 1 2 1 0 errors 0 {..}"
    FINISHED_GROUP = re.compile(r'^Finished group (\d+): score (\S+) pairs (\d+) (\d+) (\d+) '
                                r'places (\d+) (\d+) (\d+) (\d+) errors (\d+) \{(.*)\}$')

    @staticmethod
    def is_ffa(config):
        return 'groups-per-runner' in config.workload['distribution']

    @staticmethod
    def record_name(config, timestamp, runner_idx):
        test_id   = int(config.workload['test']['id'])
        result_id = int(config.workload['result']['id'])
        return 'PGNs/%d.%d.%d.%d.ffa.jsonl' % (test_id, result_id, timestamp, runner_idx)

    @staticmethod
    def command(config, dev_cmd, base_cmd, scale_factor, timestamp, runner_idx):

        test   = config.workload['test']
        groups = config.workload['distribution']['groups-per-runner']

        command = [sys.executable, '-u', 'ffa_match.py',
            '--engine1', os.path.join('Engines', dev_cmd),
            '--engine2', os.path.join('Engines', base_cmd)]

        # Every option is passed to the engine, but Threads: ffa_match.py runs one search per engine
        for flag, branch in (('--option1', 'dev'), ('--option2', 'base')):
            for name, value in re.findall(r'(\S+?)=("[^"]*"|\'[^\']*\'|\S*)', test[branch]['options']):
                if name != 'Threads':
                    command += [flag, '%s=%s' % (name, value.strip('"\''))]

        # The Server requires Dev and Base to share the time control: --tc/--inc/--margin, or a fixed limit
        command += scale_time_control(config.workload, scale_factor, 'dev')

        command += [
            '--concurrency', str(config.workload['distribution']['concurrency-per']),
            '--max-groups' , str(groups),
            '--seed'       , str(test['book_seed']),
            '--group-lines', '--quiet',
            '--out'        , FfaRunner.record_name(config, timestamp, runner_idx),
        ]

        # Each runner plays its own slice of the shuffled book
        if test['book']['name'].upper() != 'NONE':
            command += ['--book', os.path.join('Books', test['book']['name']),
                        '--book-start', str(test['book_index'] + runner_idx * groups)]

        return command

    @staticmethod
    def parse(line):

        # A finished group as a result for the Server, or None
        if not (match := FfaRunner.FINISHED_GROUP.match(line)):
            return None

        score            = float(match.group(2))
        wins, draws, los = (int(match.group(x)) for x in (3, 4, 5))
        places           = [int(match.group(x)) for x in (6, 7, 8, 9)]
        errors           = int(match.group(10))

        return {
            'group'      : int(match.group(1)),
            'ffa'        : [1, score, score * score] + places,
            'trinomial'  : [los, draws, wins],
            'pentanomial': [0, 0, 0, 0, 0],
            'crashes'    : 0,
            'timelosses' : 0,
            'illegals'   : errors, # illegal moves, or no move, as seen by ffa_match.py's referee
            'reasons'    : match.group(11),
        }

    @staticmethod
    def describe(result, groups):
        score  = result['ffa'][1]
        places = '/'.join(str(x) for x in result['ffa'][3:])
        text   = 'Group %d/%d: score %.3f, Dev places 1st/2nd/3rd/4th %s' % (result['group'] + 1, groups, score, places)
        if result['illegals']:
            text += ', %d errors' % (result['illegals'])
        return text

    @staticmethod
    def report_errors(config, timestamp, runner_cnt):

        # Games in which an engine played an illegal move or gave none, with the engines' recent I/O
        for x in range(runner_cnt):
            fname = FfaRunner.record_name(config, timestamp, x)
            if not os.path.isfile(fname):
                continue
            with open(fname, encoding='utf-8') as fin:
                for line in fin:
                    record = json.loads(line) if line.strip() else {}
                    for error in record.get('errors', []):
                        details = json.dumps({ k : record.get(k) for k in ('pattern', 'fen', 'moves', 'traces') }, indent=1)
                        ServerReporter.report_engine_error(config, 'FFA: %s' % (error), details)

def run_and_parse_ffa_runner(config, command, runner_idx, results_queue, abort_flag, runners):

    # As run_and_parse_runner(), for ffa_match.py: one result per finished group

    if abort_flag.is_set():
        return

    print('\n[#%d] Launching FFA match runner...\n%s\n' % (runner_idx, shlex.join(command)))

    env    = dict(os.environ, PYTHONIOENCODING='utf-8')
    runner = Popen(command, stdout=PIPE, stderr=STDOUT, env=env)
    runners.append(runner)

    output = collections.deque(maxlen=100)
    groups = config.workload['distribution']['groups-per-runner']

    for line in iter(runner.stdout.readline, b''):

        if abort_flag.is_set():
            break

        line = line.decode('utf-8', errors='replace').strip()
        output.append(line)

        if (result := FfaRunner.parse(line)):
            print('[#%d] %s' % (runner_idx, FfaRunner.describe(result, groups)))
            result['runner_idx'] = runner_idx
            results_queue.put(result)

        elif line and not line.startswith(('A = ', 'B = ', 'patterns ', '=== result', 'groups ', 'game ends', 'time ')):
            print('[#%d] %s' % (runner_idx, line))

    if abort_flag.is_set():
        kill_process_tree(runner.pid)

    if runner.wait() in (0, 130) or abort_flag.is_set():
        return

    results_queue.put({
        'ffa'        : [0, 0.0, 0.0, 0, 0, 0, 0],
        'trinomial'  : [0, 0, 0],
        'pentanomial': [0, 0, 0, 0, 0],
        'crashes'    : 1,
        'timelosses' : 0,
        'illegals'   : 0,
        'runner_idx' : runner_idx,
    })
    abort_flag.set()

    message = 'FFA match runner failed, exit code %d' % (runner.returncode)
    raise utils.OpenBenchMatchRunnerFailedException(message, '\n'.join(output))

class FastchessRunner:

    ## Tests of 2-player variant engines (the Workload's test.variant), such as duck chess. They are
    ## played by the fastchess named in the Workload's 'runner': a pinned commit of a fork that knows
    ## the variant, ie Silverrzz/fastchess. It is built once per commit, into Runners/

    # Fastchess, ie "Finished game 3 (duck-dev vs duck-base): 1-0 {White wins by king capture}"
    FINISHED_GAME = re.compile(r'^Finished game (\d+) \((.+) vs (.+)\): (1-0|0-1|1/2-1/2) \{(.*)\}$')

    # Fastchess's own progress and running totals, which cover only this Workload's games
    QUIET_LINE = re.compile(r'^(Started game|Results of|Elo:|LOS:|Games:|Ptnml|WL/DD|--------|'
        r'Indexing opening suite|Finished match|Total Time|Saved results|Started tournament)')

    @staticmethod
    def is_variant(config):
        return bool(config.workload['test'].get('variant'))

    @staticmethod
    def is_android(config):
        return config.os_name == 'Android' or 'ANDROID_ROOT' in os.environ

    @staticmethod
    def binary(config):
        # Android builds use their own flags (see build()), so they are kept apart, which also
        # replaces client 71's -march=native builds
        runner = config.workload['runner']
        folder = '%s-%s' % (runner['name'], runner['ref'][:12])
        folder += '-android' if FastchessRunner.is_android(config) else ''
        return os.path.join('Runners', folder, runner['name'] + ('.exe' if IS_WINDOWS else ''))

    @staticmethod
    def build(config):

        # Each commit of the runner is built once, and kept
        binary = FastchessRunner.binary(config)
        if os.path.isfile(binary):
            return binary

        runner = config.workload['runner']
        url    = '%s/archive/%s.zip' % (runner['repo'].rstrip('/'), runner['ref'])
        print('\nBuilding %s from %s at %s...' % (runner['name'], runner['repo'], runner['ref'][:12]))

        response = requests.get(url, timeout=TIMEOUT_HTTP)
        if response.status_code != 200:
            raise utils.OpenBenchBuildFailedException(
                '%s download failed' % (runner['name']), 'HTTP %d from %s' % (response.status_code, url))

        with tempfile.TemporaryDirectory() as temp_dir:

            zip_path = os.path.join(temp_dir, 'runner.zip')
            with open(zip_path, 'wb') as fout:
                fout.write(response.content)

            # GitHub's archives hold one folder, named after the repository and commit
            with zipfile.ZipFile(zip_path) as archive:
                archive.extractall(os.path.join(temp_dir, 'src'))
            src_dir = os.path.join(temp_dir, 'src', os.listdir(os.path.join(temp_dir, 'src'))[0])

            # Build with as many jobs as the Worker may use for games, and our C++ compiler
            command = ['make', '-j%d' % (config.threads), 'CXX=%s' % (config.cxx_comp)]

            # On Android: fastchess links -lstdc++fs on Linux, which Android's libc++ doesn't
            # have; and built with -march=native it died at once with SIGILL on a Snapdragon
            # tablet (Cortex-X4/A720/A520, whose kernel doesn't enable SVE), where a plain
            # ARMv8 build runs. Its speed doesn't matter, so build it for plain ARMv8
            if FastchessRunner.is_android(config):
                command += ['LDFLAGS=-pthread', 'NATIVE=']

            process = Popen(command, cwd=src_dir, stdout=PIPE, stderr=STDOUT)
            output  = process.communicate()[0].decode('utf-8', errors='replace')
            built   = os.path.join(src_dir, os.path.basename(binary))

            if process.returncode or not os.path.isfile(built):
                print('Failed to build %s\n\nCompiler Output:' % (runner['name']))
                for line in output.split('\n'):
                    print('> %s' % (line))
                raise utils.OpenBenchBuildFailedException('%s build failed' % (runner['name']), output)

            os.makedirs(os.path.dirname(binary), exist_ok=True)
            shutil.move(built, binary)

        print('Built %s' % (binary))
        return binary

    @staticmethod
    def engine_name(config, branch):
        # Unique, even in self-play, and shown in the PGNs, ie "duckchess_stockfish-dev"
        return '%s-%s' % (config.workload['test'][branch]['engine'], branch)

    @staticmethod
    def time_control(config, scale_factor, branch):

        # The kind of limit was checked by the Server: nodes, depth, movetime, or a clock
        control = config.workload['test'][branch]['time_control'].upper()

        if (match := re.search(r'(N|D)=(\d+)', control)):
            return ['tc=inf', '%s=%s' % ({ 'N' : 'nodes', 'D' : 'depth' }[match.group(1)], match.group(2))]

        if (match := re.search(r'MT=(\d+)', control)):
            return ['st=%.3f' % (float(match.group(1)) * scale_factor / 1000), 'timemargin=250']

        # Seconds, scaled by this machine's NPS, with upstream OpenBench's time margin
        match = re.fullmatch(r'(\d*\.?\d+)(\+(\d*\.?\d+))?', control)
        if not match:
            raise utils.OpenBenchFatalWorkerException('Unsupported time control: %s' % (control))
        base, inc = float(match.group(1)) * scale_factor, float(match.group(3) or 0) * scale_factor
        return ['tc=%.3f+%.4f' % (base, inc), 'timemargin=250']

    @staticmethod
    def engine_settings(config, command, branch, scale_factor, runner_idx):

        options = config.workload['test'][branch]['options']

        # Add any of the custom SPSA settings
        if config.workload['test']['type'] == 'SPSA':
            for param, data in config.workload['spsa'].items():
                options += ' %s=%s' % (param, str(data[branch][runner_idx]))

        flags = ['cmd=%s' % (os.path.join('Engines', command)), 'name=%s' % (FastchessRunner.engine_name(config, branch))]
        flags += FastchessRunner.time_control(config, scale_factor, branch)

        for name, value in re.findall(r'(\S+?)=("[^"]*"|\'[^\']*\'|\S*)', options):
            flags.append('option.%s=%s' % (name, value.strip('"\'')))

        return ['-engine'] + flags

    @staticmethod
    def command(config, binary, dev_cmd, base_cmd, scale_factor, timestamp, runner_idx):

        test   = config.workload['test']
        runner = config.workload['runner']
        book   = test['book']['name']
        pairs  = config.workload['distribution']['rounds-per-runner'] // 2

        # The 960 form of the variant for Fischer Random books, as upstream OpenBench decides it
        is_frc  = any(x in book.upper() for x in ('FRC', '960', 'FISCHER'))
        variant = runner['variant_960'] if is_frc else runner['variant']

        command  = [binary, '-variant', variant, '-recover', '-testEnv']
        command += FastchessRunner.engine_settings(config, dev_cmd, 'dev', scale_factor, runner_idx)
        command += FastchessRunner.engine_settings(config, base_cmd, 'base', scale_factor, runner_idx)

        # Every opening is played twice, with the colours swapped: games 2k-1 and 2k are a pair
        command += ['-concurrency', str(config.workload['distribution']['concurrency-per']),
                    '-rounds', str(pairs), '-games', '2', '-repeat']

        # Each runner plays its own slice of the shuffled book
        if book.upper() != 'NONE':
            start    = test['book_index'] + runner_idx * pairs
            command += ['-openings', 'file=%s' % (os.path.join('Books', book)),
                        'format=%s' % (book.split('.')[-1]), 'order=random', 'start=%d' % (start),
                        '-srand', str(test['book_seed'])]

        if test['win_adj'] != 'None':
            command += ['-resign'] + test['win_adj'].split()
        if test['draw_adj'] != 'None':
            command += ['-draw'] + test['draw_adj'].split()

        return command + ['-pgnout', 'file=%s' % (FastchessRunner.pgn_name(config, timestamp, runner_idx))]

    @staticmethod
    def pgn_name(config, timestamp, runner_idx):
        test_id   = int(config.workload['test']['id'])
        result_id = int(config.workload['result']['id'])
        return 'PGNs/%d.%d.%d.%d.pgn' % (test_id, result_id, timestamp, runner_idx)

    @staticmethod
    def update_results(config, results, line):

        if not (match := FastchessRunner.FINISHED_GAME.match(line)):
            return

        game, white, result, reason = int(match.group(1)), match.group(2), match.group(4), match.group(5)

        # Dev's score in the game: 0, 1 or 2 half points
        dev_white = white == FastchessRunner.engine_name(config, 'dev')
        score     = 1 if result == '1/2-1/2' else 2 * ((result == '1-0') == dev_white)

        results['crashes'   ] += 'disconnect' in reason or 'stall' in reason
        results['timelosses'] += 'on time' in reason
        results['illegals'  ] += 'illegal' in reason
        results['games'][game] = (score, reason)

        # Games 2k-1 and 2k are played from the same opening
        first  = game if game % 2 else game - 1
        if first not in results['games'] or first + 1 not in results['games']:
            return

        (s1, reason1), (s2, reason2) = results['games'].pop(first), results['games'].pop(first + 1)
        results['trinomial'  ][s1] += 1
        results['trinomial'  ][s2] += 1
        results['pentanomial'][s1 + s2] += 1

        verdicts = ['Dev Double Loss (-2)', 'Dev Loss (-1)', 'Tie (=0)', 'Dev Win (+1)', 'Dev Double Win (+2)']
        outcomes = ['Loss', 'Draw', 'Win']
        return (first + 1) // 2, '%s [G1: %s, %s; G2: %s, %s]' % (
            verdicts[s1 + s2], outcomes[s1], reason1, outcomes[s2], reason2)

    @staticmethod
    def report_errors(config, timestamp, runner_cnt):

        # Games ending in a crash, a stall or an illegal move, with the game as fastchess saved it
        for x in range(runner_cnt):
            fname = FastchessRunner.pgn_name(config, timestamp, x)
            if not os.path.isfile(fname):
                continue
            with open(fname, encoding='utf-8', errors='replace') as fin:
                games = re.split(r'\n(?=\[Event )', fin.read())
            for game in games:
                # The last comment ends with the termination, ie "{-0.24/3 0.086s, White disconnects}"
                if (match := re.search(r'\{([^{}]*(disconnects|stalls|illegal move)[^{}]*)\}\s*(1-0|0-1|1/2-1/2)\s*$', game)):
                    reason = match.group(1).split(', ')[-1]
                    ServerReporter.report_engine_error(config, 'Fastchess: %s' % (reason), game)

def run_and_parse_fastchess(config, command, runner_idx, results_queue, abort_flag, runners):

    # As run_and_parse_runner(), for fastchess: one result per finished game pair

    if abort_flag.is_set():
        return

    print('\n[#%d] Launching fastchess...\n%s\n' % (runner_idx, shlex.join(command)))

    runner = Popen(command, stdout=PIPE, stderr=STDOUT)
    runners.append(runner)

    results = {
        'trinomial'   : [0, 0, 0],       # LDW
        'pentanomial' : [0, 0, 0, 0, 0], # LL DL DD DW WW
        'games'       : {},              # game number : (Dev's score, termination)
        'crashes'     : 0,
        'timelosses'  : 0,
        'illegals'    : 0,
    }

    output = collections.deque(maxlen=100)
    pairs  = config.workload['distribution']['rounds-per-runner'] // 2

    for line in iter(runner.stdout.readline, b''):

        if abort_flag.is_set():
            break

        line = line.decode('utf-8', errors='replace').strip()
        output.append(line)

        if line.startswith('Finished game'):
            if (pair := FastchessRunner.update_results(config, results, line)):
                print('[#%d] Pair %d/%d: %s' % (runner_idx, pair[0], pairs, pair[1]))

        elif line and not FastchessRunner.QUIET_LINE.match(line):
            print('[#%d] %s' % (runner_idx, line))

        # Add to the results queue every time we have a game-pair finished
        if any(results['pentanomial']):

            results_queue.put({
                'trinomial'   : list(results['trinomial']),
                'pentanomial' : list(results['pentanomial']),
                'crashes'     : results['crashes'],
                'timelosses'  : results['timelosses'],
                'illegals'    : results['illegals'],
                'runner_idx'  : runner_idx,
            })

            results['trinomial'  ] = [0, 0, 0]
            results['pentanomial'] = [0, 0, 0, 0, 0]
            results['crashes'    ] = 0
            results['timelosses' ] = 0
            results['illegals'   ] = 0

    if abort_flag.is_set():
        kill_process_tree(runner.pid)

    if runner.wait() == 0 or abort_flag.is_set():
        return

    results_queue.put({
        'trinomial'   : [0, 0, 0],
        'pentanomial' : [0, 0, 0, 0, 0],
        'crashes'     : 1,
        'timelosses'  : 0,
        'illegals'    : 0,
        'runner_idx'  : runner_idx,
    })
    abort_flag.set()

    message = 'Fastchess failed, exit code %d' % (runner.returncode)
    raise utils.OpenBenchMatchRunnerFailedException(message, '\n'.join(output))

class ResultsReporter(object):

    ## Handles idle looping while reading from the results Queue that the match runner
    ## workers place results into. Once finished, this class can be used to collect
    ## all of the errors in the game records, and send them back to the server.

    def __init__(self, config, tasks, results_queue, abort_flag):
        self.config        = config
        self.tasks         = tasks
        self.results_queue = results_queue
        self.abort_flag    = abort_flag

    def process_until_finished(self):

        self.last_report = 0
        self.pending     = []

        self.pairs_sent    = 0    # Game pairs this Worker has reported, for this Workload
        self.pairs_printed = 0    # Game pairs reported when the Test's results were last printed
        self.stats         = None # The Test's latest results from the Server, if not yet printed

        # Don't report until finished, for BULK SPSA tests
        self.bulk = self.config.workload['test']['type'] == 'SPSA'
        self.bulk = self.bulk and self.config.workload['reporting_type'] == 'BULK'

        # Block up-to 5 seconds to get a new result
        def get_next_result():
            try: return self.results_queue.get(timeout=5)
            except queue.Empty: return False

        # Collect results until all Tasks are done
        while any(not task.done() for task in self.tasks):

            result = get_next_result()
            if result:
                self.pending.append(result)

            # Send results, or a heartbeat, every REPORT_INTERVAL seconds until done
            if self.send_results(report_interval=REPORT_INTERVAL):
                return self.print_stats()

            # Kill everything if openbench.exit is created
            if os.path.isfile('openbench.exit'):
                return self.abort_flag.set()

            # A match runner failed. Stop waiting on the rest, but keep the
            # results of the game pairs that were completed before the failure
            if self.abort_flag.is_set():
                break

        # Exhaust the Results Queue completely since Tasks are done
        while True:
            result = get_next_result()
            if result:
                self.pending.append(result)
            else:
                break

        # Send any remaining results immediately, and show where the Test now stands
        self.send_results(report_interval=0, final_report=True)
        self.print_stats()

    def send_results(self, report_interval, final_report=False):

        # Do not send more often than report_interval dictates
        if self.last_report + report_interval > time.time():
            return False

        try:

            # Heartbeat when no results, or still awaiting bulk results
            if not self.pending or (self.bulk and not final_report):
                response = ServerReporter.report_heartbeat(self.config).json()
                self.last_report = time.time()

            else: # Send all of the queued Results at once
                response = ServerReporter.report_results(self.config, self.pending).json()
                self.last_report = time.time()
                # FFA results count groups, so the Test's results are printed every RATING_INTERVAL groups
                self.pairs_sent += sum(sum(result['pentanomial']) + result.get('ffa', [0])[0] for result in self.pending)
                self.pending = []

                # The Server replies with the whole Test's results, from every Worker.
                # Print them every RATING_INTERVAL game pairs, and when the Workload ends
                if 'stats' in response:
                    self.stats = response['stats']
                    if self.pairs_sent // RATING_INTERVAL > self.pairs_printed // RATING_INTERVAL:
                        self.print_stats()

            # If the test ended, kill all tasks
            if 'stop' in response:
                self.abort_flag.set()

            # Signal an exit if the test ended
            return 'stop' in response

        except (BadVersionException, utils.OpenBenchFatalWorkerException):
            raise

        except Exception:
            traceback.print_exc()
            print ('[Note] Failed to upload results to server...')
            self.last_report = time.time()

    def print_stats(self):

        if not self.stats:
            return

        # Framed like Fastchess's results, which OpenBench Workers showed per Workload
        separator = '-' * 50
        lines     = [separator, self.results_header(), self.stats, separator]

        # One write, so that the lines of finished game pairs cannot split the block
        sys.stdout.write('\n'.join(lines) + '\n')
        sys.stdout.flush()

        self.pairs_printed = self.pairs_sent
        self.stats         = None

    def results_header(self):

        # Fastchess style, ie "Results of dev vs base (10+0.1, 1t, 64MB, book.txt):"
        test = self.config.workload['test']

        # Fastchess shows "1t - 2t" when the engines differ, and one value when they match
        def both(dev, base):
            return dev if dev == base else '%s - %s' % (dev, base)

        def option(branch, name):
            match = re.search(r'(?<!\S)%s=(\S+)' % (name), test[branch]['options'])
            return match.group(1) if match else '?'

        # Shortened as in Fastchess, ie "10.0+0.10" becomes "10+0.1". Others are left as is
        def time_control(branch):
            match = re.fullmatch(r'(\d*\.?\d+)(\+(\d*\.?\d+))?', test[branch]['time_control'])
            if not match:
                return test[branch]['time_control']
            base, inc = float(match.group(1)), float(match.group(3) or 0)
            return '%g+%g' % (base, inc) if inc else '%g' % (base)

        fields = [
            both(time_control('dev'), time_control('base')),
            both(option('dev', 'Threads') + 't', option('base', 'Threads') + 't'),
            both(option('dev', 'Hash') + 'MB', option('base', 'Hash') + 'MB'),
        ]

        if test['book']['name'].upper() != 'NONE':
            fields.append(test['book']['name'])

        return 'Results of %s vs %s (%s):' % (test['dev']['name'], test['base']['name'], ', '.join(fields))

    def send_errors(self, timestamp, runner_cnt):

        for x in range(runner_cnt):

            # For any game with a stalled engine or an illegal move, report it
            for record in MatchRunner.read_records(self.config, timestamp, x):
                if (error := MatchRunner.get_error_reason(self.config, record)):
                    as_str = MatchRunner.pretty_format(record)
                    ServerReporter.report_engine_error(self.config, error, as_str)


def get_version(program):

    for opt in [ '--version', 'version', '-v', '-version' ]:
        try:
            process = Popen([program, opt], stdout=PIPE, stderr=PIPE)
            stdout  = process.communicate()[0].decode('utf-8')
            return re.search(r'\d+\.\d+(\.\d+)?', stdout).group()
        except: pass

    raise Exception('All attempts to get the version of %s failed' % (program))

def cpu_core_names():

    # lscpu lists one "Model name" per core type, e.g. each cluster of an ARM
    # big.LITTLE CPU, whereas py-cpuinfo only reports the first one. Returns
    # the distinct names in lscpu's order, or nothing where lscpu is missing
    try:
        env     = dict(os.environ, LC_ALL='C')
        process = Popen(['lscpu'], stdout=PIPE, stderr=PIPE, env=env)
        stdout  = process.communicate(timeout=10)[0].decode('utf-8', errors='ignore')
    except Exception:
        return []

    names = []
    for line in stdout.splitlines():
        if line.strip().startswith('Model name:'):
            name = line.split(':', 1)[1].strip()
            if name and name not in names:
                names.append(name)

    return names

def locate_utility(util, force_exit=True, report_error=True):

    try: return get_version(util)

    except Exception:
        if report_error: print('[Error] Unable to locate %s' % (util))
        if force_exit: sys.exit()

def add_msys2_to_path():

    # MSYS2's compilers go first on PATH, since DLLs from other programs earlier
    # on PATH can make g++ fail silently. Its usr\bin, for make, goes last, since
    # it also holds a python.exe without the Client's packages. Only this process
    # and its children see the change, and repeated calls leave PATH unchanged
    root = os.environ.get('MSYS2_ROOT', r'C:\msys64')
    ucrt = os.path.join(root, 'ucrt64', 'bin')
    usr  = os.path.join(root, 'usr', 'bin')

    if not os.path.isfile(os.path.join(ucrt, 'g++.exe')):
        return

    ours  = [os.path.normcase(x) for x in (ucrt, usr)]
    paths = [x for x in os.environ['PATH'].split(os.pathsep)
             if x and os.path.normcase(x.rstrip('\\')) not in ours]

    os.environ['PATH'] = os.pathsep.join([ucrt] + paths + [usr])
    print('\nUsing MSYS2 from %s' % (root))

def process_descendants(parent):

    try:
        return parent.children(recursive=True)

    # psutil confirms that each child started after its parent, using the boot time
    # in /proc/stat, which Android does not let apps read. Follow parent ids alone
    except psutil.AccessDenied:
        pass

    by_parent = collections.defaultdict(list)
    for process in psutil.process_iter(['ppid']):
        by_parent[process.info['ppid']].append(process)

    # Walk down from the parent, guarding against a cycle from a reused pid
    found, seen, stack = [], set(), [parent.pid]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        for child in by_parent[pid]:
            found.append(child)
            stack.append(child.pid)

    return found

def kill_process_tree(pid):

    # Kill a process, and every process it spawned. The parent goes first, so
    # that it cannot launch any replacements for the children being killed
    try:
        parent   = psutil.Process(pid)
        children = process_descendants(parent)
    except psutil.NoSuchProcess:
        return

    for process in [parent] + children:
        try: process.kill()
        except psutil.NoSuchProcess: pass

    psutil.wait_procs([parent] + children, timeout=5)


def read_device_id():

    # A random id, made once and kept in the Client folder. The Server knows a
    # restarted Client by it as the same device, which keeps its Sleep order
    try:
        with open('device_id.txt') as fin:
            device = fin.read().strip()
        if re.fullmatch(r'[0-9a-f]{32}', device):
            return device
    except OSError:
        pass

    device = uuid.uuid4().hex
    with open('device_id.txt', 'w') as fout:
        fout.write(device + '\n')
    return device

def cleanup_client():

    SECONDS_PER_DAY   = 60 * 60 * 24
    SECONDS_PER_WEEK  = SECONDS_PER_DAY * 7

    file_age = lambda x: time.time() - os.path.getmtime(x)

    for file in os.listdir('PGNs'):
        if file_age(os.path.join('PGNs', file)) > SECONDS_PER_DAY:
            os.remove(os.path.join('PGNs', file))

    for file in os.listdir('Engines'):
        if file_age(os.path.join('Engines', file)) > SECONDS_PER_DAY:
            os.remove(os.path.join('Engines', file))

    for file in os.listdir('Networks'):
        if file_age(os.path.join('Networks', file)) > SECONDS_PER_WEEK:
            os.remove(os.path.join('Networks', file))

    # Datagen data must end up as .bin.xz, the only files that are uploaded
    datagen.compress_leftover_files()

def scale_time_control(workload, scale_factor, branch):

    # Extract everything from the workload dictionary
    time_control  = workload['test'][branch]['time_control']

    # Searching for Nodes or Depth time controls ("N=", "D=")
    pattern = r'(?P<mode>((N))|(D))=(?P<value>(\d+))'
    results = re.search(pattern, time_control.upper())

    # No scaling is needed for fixed nodes or fixed depth games
    if results:
        mode, value = results.group('mode', 'value')
        return ['--%s' % ({'N' : 'nodes', 'D' : 'depth'}[mode]), value]

    # Searching for MoveTime or Fixed Time Controls ("MT="), given in milliseconds
    pattern = r'(?P<mode>(MT))=(?P<value>(\d+))'
    results = re.search(pattern, time_control.upper())

    # Scale the time based on this machine's NPS
    if results:
        mode, value = results.group('mode', 'value')
        return ['--movetime', str(max(1, round(float(value) * scale_factor)))]

    # Searching for "X/Y+Z" time controls, given in seconds
    pattern = r'(?P<moves>(\d+/)?)(?P<base>\d*(\.\d+)?)(?P<inc>\+(\d+\.)?\d+)?'
    results = re.search(pattern, time_control)
    moves, base, inc = results.group('moves', 'base', 'inc')

    # The Server never creates cyclic Workloads, as match.py cannot play them
    if moves:
        raise utils.OpenBenchFatalWorkerException('Cyclic time controls are not supported')

    # Scale the time based on this machine's NPS, as milliseconds for match.py
    base = float(base) * scale_factor * 1000
    inc  = float(inc.lstrip('+') if inc else 0.0) * scale_factor * 1000

    # Add a time Margin to avoid time losses, as was done for Fastchess
    return ['--tc', str(max(1, round(base))), '--inc', str(round(inc)), '--margin', '250']

def determine_scale_factor(config, dev_name, base_name):

    # Run the benchmarks and compute the scaling NPS value
    dev_nps  = safe_run_benchmarks(config, 'dev' , dev_name )
    base_nps = safe_run_benchmarks(config, 'base', base_name)
    ServerReporter.report_nps(config, dev_nps, base_nps)

    # FFA tests play their nominal time control. On the laptop the loaded bench ranged from 266k
    # to 444k NPS (thermal throttling), which scaled one test's time control from 1.8x to 3x.
    # The benches above still check the build (Bench) and report the speed
    if FfaRunner.is_ffa(config):
        print ('\nScale Factor: 1 (FFA tests are not scaled)')
        return 1.0

    # Variant tests too: the duck engine's speed will change a lot as features are added, and
    # scaling against a fixed reference would stretch every test as master gets slower. Engines
    # whose speed is settled (EngineConfig.scaled, ie Duckfish) are scaled as Teams tests are
    if FastchessRunner.is_variant(config) and not config.workload['test'].get('scaled'):
        print ('\nScale Factor: 1 (variant tests are not scaled)')
        return 1.0

    dev_factor = base_factor = None

    # Scaling is only done relative to the Dev Engine
    if config.workload['test']['scale_method'] == 'DEV':
        factor = config.workload['test']['scale_nps'] / dev_nps
        print ('\nScale Factor (Using Dev): %.4f' % (factor))

    # Scaling is only done relative to the Base Engine
    elif config.workload['test']['scale_method'] == 'BASE':
        factor = config.workload['test']['scale_nps'] / base_nps
        print ('\nScale Factor (Using Base): %.4f' % (factor))

    # Scaling is done using an average of both Engines
    else:
        dev_factor  = config.workload['test']['scale_nps'] / dev_nps
        base_factor = config.workload['test']['scale_nps'] / base_nps
        factor      = (dev_factor + base_factor) / 2
        print ('\nScale Factor (Using Dev ): %.4f' % (dev_factor))
        print ('Scale Factor (Using Base): %.4f' % (base_factor))
        print ('Scale Factor (Using Both): %.4f' % (factor))

    return factor

## Functions interacting with the OpenBench server that establish the initial
## connection and then make simple requests to retrieve Workloads as json objects

def server_configure_worker(config):

    # Server tells us how to build or obtain binaries
    target = utils.url_join(config.server, 'clientGetBuildInfo')
    data   = requests.get(target, timeout=TIMEOUT_HTTP).json()

    config.scan_for_compilers(data)      # Public engine build tools
    config.scan_for_private_tokens(data) # Private engine access tokens
    config.scan_for_cpu_flags(data)      # For executing binaries
    config.determine_isa()               # Stockfish-style ISA of this machine
    config.machine_id = None             # None, until registration occurs for a session

    system_info = {
        'compilers'      : config.compilers,      # Key: Engine, Value: (Compiler, Version)
        'tokens'         : config.git_tokens,     # Key: Engine, Value: True, for tokens we have
        'cpu_flags'      : config.cpu_flags,      # List of CPU flags found in the Client or Server
        'cpu_name'       : config.cpu_name,       # Raw CPU name as per py-cpuinfo
        'isa_name'       : config.isa_name,       # Stockfish-style ISA, e.g. x86-64-avx2
        'os_name'        : config.os_name,        # Should be Windows, Linux, or Darwin
        'os_ver'         : config.os_ver,         # Release version of the OS
        'python_ver'     : config.python_ver,     # Python version running the Client
        'mac_address'    : config.mac_address,    # Used to softly verify the Machine IDs
        'logical_cores'  : config.logical_cores,  # Logical cores, to differentiate hyperthreads
        'physical_cores' : config.physical_cores, # Physical cores, to differentiate hyperthreads
        'ram_total_mb'   : config.ram_total_mb,   # Total RAM on the system, to avoid over assigning
        'machine_id'     : config.machine_id,     # Assigned value, or None. Will be replaced if wrong
        'machine_name'   : config.identity,       # Optional pseudonym for the machine, otherwise None
        'device_id'      : config.device_id,      # Lets a restarted Client keep its Sleep order
        'concurrency'    : config.threads,        # Threads to use to play games
        'sockets'        : config.sockets,        # Match runner copies, usually equal to Socket count
        'syzygy_max'     : config.syzygy_max,     # Always 0, since 4PC has no tablebases
        'noisy'          : config.noisy,          # Whether our results are unstable for time-based workloads
        'focus'          : config.focus,          # List of engines we have a preference to help
        'only'           : config.only,           # List of engines we are willing to help, exclusively
        'cli_options'    : config.cli_options,    # Command line options except for credentials and server
        'cxx_comp'       : config.cxx_comp,       # C++ Compiler found during check_requirements()
        'runner_ver'     : config.runner_ver,     # Match runner identity, set during check_requirements()
        'client_ver'     : CLIENT_VERSION,        # Version of the Client, which the server may reject
    }

    payload = {
        'username'    : config.username,
        'password'    : config.password,
        'system_info' : json.dumps(system_info),
    }

    # Send all of this to the server, and get a Machine Id + Secret Token
    target   = utils.url_join(config.server, 'clientWorkerInfo')
    response = requests.post(target, data=payload, timeout=TIMEOUT_HTTP).json()

    # Throw all the way back to the client.py
    if 'Bad Client Version' in response.get('error', ''):
        print('\n[Note] %s' % (response['error']))
        raise BadVersionException()

    # The 'error' header is included if there was an issue
    if 'error' in response:
        raise utils.OpenBenchFatalWorkerException(response['error'])

    # Store machine_id, and the secret for this session
    config.machine_id   = response['machine_id']
    config.secret_token = response['secret']

def server_request_workload(config):

    # Asleep, the request repeats every minute without saying so
    if not config.asleep:
        print('\nRequesting Workload from Server...')

    # Forget blacklisted Workloads after a while, since a Test may have been fixed
    config.blacklist = { id : t for id, t in config.blacklist.items() if time.time() - t < BLACKLIST_TIME }

    payload  = { 'machine_id' : config.machine_id, 'secret' : config.secret_token, 'blacklist' : list(config.blacklist) }
    payload.update(battery.report())
    target   = utils.url_join(config.server, 'clientGetWorkload')
    response = requests.post(target, data=payload, timeout=TIMEOUT_HTTP)

    # Server errors produce garbage back, which we should not alarm a user with
    try: response = response.json()
    except json.decoder.JSONDecodeError:
        raise utils.OpenBenchBadServerResponseException() from None

    # Throw all the way back to the client.py
    if 'Bad Client Version' in response.get('error', ''):
        print('\n[Note] %s' % (response['error']))
        raise BadVersionException()

    # Something very bad happened. Re-initialize the Client
    if 'error' in response:
        raise utils.OpenBenchFatalWorkerException(response['error'])

    # Log the start of a new Workload
    if 'workload' in response:
        dev_engine  = response['workload']['test']['dev' ]['engine']
        dev_name    = response['workload']['test']['dev' ]['name'  ]
        base_engine = response['workload']['test']['base']['engine']
        base_name   = response['workload']['test']['base']['name'  ]
        print('Workload [%s] %s vs [%s] %s\n' % (dev_engine, dev_name, base_engine, base_name))

    # Put to sleep on the Machines page: no Workloads, but keep asking, to hear of a Wake
    if response.get('sleep') and not config.asleep:
        print('\nAsleep: taking no workloads until this Machine is woken on the Machines page')
    elif config.asleep and not response.get('sleep'):
        print('\nWoken up')
    config.asleep = bool(response.get('sleep'))

    config.workload = response.get('workload', None)


def complete_workload(config):

    # Datagen Workloads run the engine's own training data generator, not games
    if config.workload['test']['type'] == 'DATAGEN':
        return complete_datagen_workload(config)

    # Download the opening book, throws an exception on corruption
    utils.download_opening_book(
        config.server,
        config.workload['test']['book']['sha'   ],
        config.workload['test']['book']['source'],
        config.workload['test']['book']['name'  ],
    )

    # Download each NNUE file, throws an exception on corruption
    dev_network  = safe_download_network_weights(config, 'dev' )
    base_network = safe_download_network_weights(config, 'base')

    # Build or download each engine, or exit if an error occured
    dev_name  = safe_download_engine(config, 'dev' , dev_network )
    base_name = safe_download_engine(config, 'base', base_network)

    # Scale time control based on the Engine's local NPS
    scale_factor = determine_scale_factor(config, dev_name, base_name)

    # Server knows how many copies of the match runner we should run
    runner_cnt      = config.workload['distribution']['runner-count']
    concurrency_per = config.workload['distribution']['concurrency-per']
    rounds_per      = config.workload['distribution']['rounds-per-runner']

    is_ffa     = FfaRunner.is_ffa(config)
    is_variant = FastchessRunner.is_variant(config)

    # Variant tests are played by fastchess, built here the first time. A failed build is
    # reported like a failed engine build, and the Test is skipped for a while
    if is_variant:
        try:
            fastchess = FastchessRunner.build(config)
        except utils.OpenBenchBuildFailedException as error:
            config.blacklist[config.workload['test']['id']] = time.time()
            ServerReporter.report_engine_error(config, error.message, error.logs)
            raise

    print () # Record this information
    print ('%d match runner copies' % (runner_cnt))
    print ('%d concurrent games per copy' % (concurrency_per))
    if is_ffa:
        print ('%d groups of 4 FFA games per match runner copy\n' % (config.workload['distribution']['groups-per-runner']))
    else:
        print ('%d total rounds per match runner copy\n' % (rounds_per))

    # Launch and manage all of the match runner workers
    with ThreadPoolExecutor(max_workers=runner_cnt) as executor:

        timestamp  = time.time()
        results    = multiprocessing.Queue()
        abort_flag = threading.Event()
        runners    = [] # Each match runner process, as launched by the workers

        tasks = [] # Create each of the match runner workers
        for x in range(runner_cnt):
            if is_ffa:
                cmd = FfaRunner.command(config, dev_name, base_name, scale_factor, timestamp, x)
                tasks.append(executor.submit(run_and_parse_ffa_runner, config, cmd, x, results, abort_flag, runners))
            elif is_variant:
                cmd = FastchessRunner.command(config, fastchess, dev_name, base_name, scale_factor, timestamp, x)
                tasks.append(executor.submit(run_and_parse_fastchess, config, cmd, x, results, abort_flag, runners))
            else:
                cmd = build_runner_command(config, dev_name, base_name, scale_factor, timestamp, x)
                tasks.append(executor.submit(run_and_parse_runner, config, cmd, x, results, abort_flag, runners))

        # Process the Queue until we exit, finish, or are told to stop by the server
        try:
            rr = ResultsReporter(config, tasks, results, abort_flag)
            rr.process_until_finished()
            MatchRunner.kill_everything(runners, dev_name, base_name)
            concurrent.futures.wait(tasks)
            if is_ffa:
                FfaRunner.report_errors(config, timestamp, runner_cnt)
            elif is_variant:
                FastchessRunner.report_errors(config, timestamp, runner_cnt)
            else:
                rr.send_errors(timestamp, runner_cnt)

        # Kill everything during an Exception, but print it
        except (Exception, KeyboardInterrupt):
            abort_flag.set()
            MatchRunner.kill_everything(runners, dev_name, base_name)
            raise

        # Variant games are PGNs, sent if requested. Fastchess keeps no per-move NPS records
        if is_variant and config.workload['test']['upload_pgns'] != 'FALSE':
            pgn_files = [FastchessRunner.pgn_name(config, timestamp, x) for x in range(runner_cnt)]
            ServerReporter.report_pgn(config, MatchRunner.compress_pgn_files(pgn_files))

        # FFA games are kept as ffa_match.py's .ffa.jsonl records in PGNs/; there are no PGN4 files
        # or per-move NPS records to send
        if not is_ffa and not is_variant:

            pgn_files = [MatchRunner.pgn_name(config, timestamp, x) for x in range(runner_cnt)]
            records   = sum([MatchRunner.read_records(config, timestamp, x) for x in range(runner_cnt)], [])

            for x in range(runner_cnt):
                MatchRunner.delete_record_sidecars(config, timestamp, x)

            # Submit NPS stats
            if config.workload['test']['type'] in ('SPRT', 'GAMES'):
                ServerReporter.report_nps_stats(config, MatchRunner.collect_nps_stats(records, scale_factor))

            # Upload the PGN if requested
            if config.workload['test']['upload_pgns'] != 'FALSE':
                ServerReporter.report_pgn(config, MatchRunner.compress_pgn_files(pgn_files))

        # A match runner exiting with an error, rather than finishing its games, is
        # usually an engine crashing. Report it, and stop taking this Workload
        if (failures := [task.exception() for task in tasks if task.exception()]):
            config.blacklist[config.workload['test']['id']] = time.time()
            for failure in failures:
                ServerReporter.report_engine_error(config, failure.message, failure.logs)
            raise failures[0]

def complete_datagen_workload(config):

    # Download the opening book, throws an exception on corruption
    utils.download_opening_book(
        config.server,
        config.workload['test']['book']['sha'   ],
        config.workload['test']['book']['source'],
        config.workload['test']['book']['name'  ],
    )

    # Download each NNUE file, throws an exception on corruption
    dev_network  = safe_download_network_weights(config, 'dev' )
    base_network = safe_download_network_weights(config, 'base')

    # Build or download each engine, or exit if an error occured
    dev_name  = safe_download_engine(config, 'dev' , dev_network )
    base_name = safe_download_engine(config, 'base', base_network)

    # Verify both benches and report this machine's speed. Nodes are never scaled
    determine_scale_factor(config, dev_name, base_name)

    book_path   = datagen.datagen_book(config)
    output_name = datagen.datagen_output_name(config)
    data_path   = output_name + '.bin'
    commands    = datagen.datagen_commands(config, book_path, output_name)

    print('\nLaunching generate_training_data...\n%s\n' % ('\n'.join(commands)))

    # True once the Server says that the Test has finished
    def heartbeat():
        try: return 'stop' in ServerReporter.report_heartbeat(config).json()
        except (BadVersionException, utils.OpenBenchFatalWorkerException): raise
        except Exception:
            traceback.print_exc()
            print ('[Note] Failed to send a heartbeat to the server...')
            return False

    # An engine that fails still leaves complete data behind, which is reported first
    try:
        datagen.run_datagen(dev_name, commands, data_path, heartbeat, REPORT_INTERVAL)
        failure = None
    except utils.OpenBenchFailedDatagenException as error:
        failure = error

    # Ctrl+C: the data written so far is complete, so it is kept as .bin.xz, like a
    # finished Workload's. Pressing Ctrl+C again skips this and leaves the .bin
    except KeyboardInterrupt:
        print('\nCompressing %s before exiting...' % (data_path))
        datagen.compress_datagen_file(data_path)
        raise

    positions, trinomial = datagen.read_datagen_results(data_path)
    print('Datagen: %d positions from %d games, kept in %s.xz' % (positions, sum(trinomial), data_path))

    if sum(trinomial):
        ServerReporter.report_results(config, [{
            'trinomial'   : trinomial,
            'pentanomial' : [0, 0, 0, 0, 0],
            'crashes'     : int(failure is not None),
            'timelosses'  : 0,
            'illegals'    : 0,
        }])

    datagen.compress_datagen_file(data_path)

    # Report the failure, and stop taking this Workload
    if failure:
        config.blacklist[config.workload['test']['id']] = time.time()
        ServerReporter.report_engine_error(config, failure.message, failure.logs)
        raise failure

def safe_download_network_weights(config, branch):

    # Wraps utils.py:download_network()
    # May raise utils.OpenBenchCorruptedNetworkException

    engine   = config.workload['test'][branch]['engine' ]
    net_name = config.workload['test'][branch]['netname']
    net_sha  = config.workload['test'][branch]['network']
    net_path = os.path.join('Networks', net_sha)

    # Not all engines use Network files
    if not net_sha or net_sha == 'None':
        return None

    credentials = (config.server, config.username, config.password)
    utils.download_network(*credentials, engine, net_name, net_sha, net_path)

    return net_path

def safe_download_engine(config, branch, net_path):

    # Wraps utils.py:prepare_engine()

    engine      = config.workload['test'][branch]['engine']
    branch_name = config.workload['test'][branch]['name']
    commit_sha  = config.workload['test'][branch]['sha']
    source      = config.workload['test'][branch]['source']
    private     = config.workload['test'][branch]['private']

    # Engines kept in a git repository on the Server's machine are downloaded from the Server itself
    if source.startswith('/'):
        source = utils.url_join(config.server, source)

    bin_name = utils.engine_binary_name(engine, commit_sha, net_path)
    out_path = os.path.join('Engines', bin_name)

    make_path = config.workload['test'][branch]['build']['path']
    compiler  = config.compilers[engine][0]

    try:
        # Compile with as many jobs as the Worker may use for games
        return utils.prepare_engine(
            engine, net_path, branch_name, source, make_path, out_path, private, compiler, config.threads)

    except utils.OpenBenchBuildFailedException as error:

        print ('Failed to build %s-%s...\n\nCompiler Output:' % (engine, branch_name))
        for line in error.logs.split('\n'):
            print ('> %s' % (line))
        print ()

        config.blacklist[config.workload['test']['id']] = time.time()
        ServerReporter.report_build_fail(config, branch, error.logs)
        raise

def safe_run_benchmarks(config, branch, engine):

    name     = config.workload['test'][branch]['name']
    expected = int(config.workload['test'][branch]['bench'])
    binary   = os.path.join('Engines', engine)

    try:
        print('\nRunning %dx Benchmarks for %s' % (config.threads, name))
        speed, nodes = bench.run_benchmark(binary, config.threads, 1, expected)

    except utils.OpenBenchBadBenchException as error:
        ServerReporter.report_bad_bench(config, error.message)
        raise

    print('Bench for %s is %d' % (name, nodes))
    print('Speed for %s is %d' % (name, speed))
    return speed


def build_runner_command(config, dev_cmd, base_cmd, scale_factor, timestamp, runner_idx):

    command  = MatchRunner.executable(config)
    command += MatchRunner.engine_settings(config, dev_cmd, 'dev', runner_idx)
    command += MatchRunner.engine_settings(config, base_cmd, 'base', runner_idx)
    command += MatchRunner.time_control_settings(config, scale_factor)
    command += MatchRunner.concurrency_settings(config)
    command += MatchRunner.book_settings(config, runner_idx)
    command += MatchRunner.resignation_settings(config)
    command += MatchRunner.output_settings(config, timestamp, runner_idx)

    return command

def run_and_parse_runner(config, command, runner_idx, results_queue, abort_flag, runners):

    # The Workload might have ended before this match runner was launched
    if abort_flag.is_set():
        return

    print('\n[#%d] Launching match runner...\n%s\n' % (runner_idx, shlex.join(command)))

    # Engine names are echoed by match.py, so don't depend on the system locale
    env    = dict(os.environ, PYTHONIOENCODING='utf-8')
    runner = Popen(command, stdout=PIPE, stderr=STDOUT, env=env)
    runners.append(runner)

    results = {

        'trinomial'   : [0, 0, 0],       # LDW
        'pentanomial' : [0, 0, 0, 0, 0], # LL DL DD DW WW
        'games'       : {},              # game_id : (result_str, termination)

        'crashes'     : 0,               # "engineN_timeout", the engine stopped responding
        'timelosses'  : 0,               # "engineN_time_loss"
        'illegals'    : 0,               # "engineN_illegal_move"
    }

    # Kept for the Server, should the match runner fail
    output = collections.deque(maxlen=100)
    pairs  = config.workload['distribution']['rounds-per-runner'] // 2

    # Read each line of output until the pipe closes and we get b'' back
    for line in iter(runner.stdout.readline, b''):

        if abort_flag.is_set():
            break

        line = line.decode('utf-8', errors='replace').strip()
        output.append(line)

        # One line per finished Pair, rather than per game
        if line.startswith('Finished game'):
            if (pair := MatchRunner.update_results(results, line)):
                print('[#%d] Pair %d/%d: %s' % (runner_idx, pair[0], pairs, pair[1]))

        elif line and not MatchRunner.QUIET_LINE.match(line):
            print('[#%d] %s' % (runner_idx, line))

        # Add to the results queue every time we have a game-pair finished
        if any(results['pentanomial']):

            # Place the results into the Queue, and be sure to copy the lists
            results_queue.put({
                'trinomial'     : list(results['trinomial']),
                'pentanomial'   : list(results['pentanomial']),
                'crashes'       : results['crashes'],
                'timelosses'    : results['timelosses'],
                'illegals'      : results['illegals'],
                'runner_idx'    : runner_idx,
            })

            # Clear out all the results, so we can start collecting a new set
            results['trinomial'  ] = [0, 0, 0]
            results['pentanomial'] = [0, 0, 0, 0, 0]
            results['crashes'    ] = 0
            results['timelosses' ] = 0
            results['illegals'   ] = 0

    # Stopped reading early, so take down the runner and its engines ourselves
    if abort_flag.is_set():
        kill_process_tree(runner.pid)

    # Exit codes: 0 when all games were played, 130 when interrupted (Ctrl+C),
    # and otherwise an error, most often after an engine crashed repeatedly
    if runner.wait() in (0, 130) or abort_flag.is_set():
        return

    # Flag the crash with the Server, and stop the other match runners
    results_queue.put({
        'trinomial'   : [0, 0, 0],
        'pentanomial' : [0, 0, 0, 0, 0],
        'crashes'     : 1,
        'timelosses'  : 0,
        'illegals'    : 0,
        'runner_idx'  : runner_idx,
    })
    abort_flag.set()

    message = 'Match runner failed, exit code %d' % (runner.returncode)
    raise utils.OpenBenchMatchRunnerFailedException(message, '\n'.join(output))

# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #
#                                                                           #
#                                                                           #
#                                                                           #
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #

def reload_local_imports():

    import battery
    import bench
    import datagen
    import datagen_upload
    import isa_detector
    import utils

    importlib.reload(battery)
    importlib.reload(bench)
    importlib.reload(datagen)
    importlib.reload(datagen_upload)
    importlib.reload(isa_detector)
    importlib.reload(utils)

def parse_arguments(client_args):

    # Pretty formatting
    p = argparse.ArgumentParser(
        formatter_class=lambda prog:
            argparse.ArgumentDefaultsHelpFormatter(prog, max_help_position=10)
    )

    # Arguments specific to worker.py
    p.add_argument('-T', '--threads' , help='Total Threads'               , required=True      )
    p.add_argument('-N', '--nsockets', help='Number of Sockets'           , default='1'        )
    p.add_argument('-I', '--identity', help='Machine pseudonym'           , required=False     )
    p.add_argument(      '--fleet'   , help='Fleet Mode'                  , action='store_true')
    p.add_argument(      '--noisy'   , help='Reject time-based workloads' , action='store_true')
    p.add_argument(      '--focus'   , help='Prefer certain engine(s)'    , nargs='+'          )
    p.add_argument(      '--only'    , help='Only help certain engine(s)' , nargs='+'          )

    # Ignore unknown arguments ( from client )
    worker_args, unknown    = p.parse_known_args()
    worker_args.cli_options = format_cli_options(worker_args)

    # Add the client args (Username, Password, and Server) to the worker args
    return argparse.Namespace(**{ **vars(client_args), **vars(worker_args) })

def format_cli_options(worker_args):

    options = []

    for name, value in vars(worker_args).items():
        if isinstance(value, list):
            options.append('--%s %s' % (name, ' '.join(map(str, value))))
        elif value is True:
            options.append('--%s' % name)
        elif value:
            options.append('--%s %s' % (name, value))

    return ' '.join(options)

# Keep this across client reloads, out of configuration reports and child processes.
_upload_token = os.environ.pop('OB_DATAGEN_TOKEN', globals().get('_upload_token'))

def run_openbench_worker(client_args):

    # Ctrl+C ends up here, after any match runners and their engines were killed.
    # Say so, rather than exiting silently, and let client.py finish exiting
    reload_local_imports()
    uploader = datagen_upload.start(_upload_token)
    try:
        work_until_stopped(client_args, uploader)

    except KeyboardInterrupt:
        print('\nWorker stopped cleanly.')
        raise

    finally:
        if uploader:
            uploader.close()

def work_until_stopped(client_args, uploader=None):

    setup_error      = '[Note] Unable to establish initial connection with the Server!'
    connection_error = '[Note] Unable to reach the server to request a workload!'

    args   = parse_arguments(client_args) # Merge client.py and worker.py args
    config = Configuration(args)          # Holds System info, args, and Workload info

    try_forever(server_configure_worker, [config], setup_error)

    # Cleanup in case openbench.exit still exists
    if os.path.isfile('openbench.exit'):
        os.remove('openbench.exit')

    while True:

        # Check for exit signal via openbench.exit
        if os.path.isfile('openbench.exit'):
            print('Exited via openbench.exit')
            sys.exit()

        try:
            # Cleanup on each workload request
            cleanup_client()
            if uploader and not uploader.gate():
                sys.exit()

            # Keep asking for a workload until we get a response
            try_forever(server_request_workload, [config], connection_error)

            # Complete the workload if there was work to be done
            if config.workload: complete_workload(config)

            # Otherwise --fleet workers will exit when there is no work
            elif config.fleet: time.sleep(TIMEOUT_ERROR); sys.exit()

            # In either case, wait before requesting again
            else: time.sleep(TIMEOUT_WORKLOAD)

        # Caught by client.py, prompting a Client Update
        except BadVersionException:
            raise BadVersionException()

        # Fatal error, fully restart the Worker
        except utils.OpenBenchFatalWorkerException:
            traceback.print_exc()
            time.sleep(TIMEOUT_ERROR)
            config = Configuration(args)

            try_forever(server_configure_worker, [config], setup_error)

        except Exception:
            traceback.print_exc()
            time.sleep(TIMEOUT_ERROR)
