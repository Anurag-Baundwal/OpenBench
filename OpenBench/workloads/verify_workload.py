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
# >>> verify_workload(request, type)
#
# Given a request, and a workload_type [TEST, TUNE, DATAGEN], verify all of
# the form inputs, collect all of the information from Github, verify all of
# the data from Github, and return a tuple of (errors, engines)
#
# For Verifying and Collection information on a Test:
#   >>> errors, (dev_info, base_info) = verify_workload(request, 'TEST')
#
# For Verifying and Collection information on a Tune:
#   >>> errors, dev_info = verify_workload(request, 'TUNE')
#
# For Verifying and Collection information on Datagen:
#   >>> errors, (dev_info, base_info) = verify_workload(request, 'DATAGEN')

import os
import re
import requests
import traceback

import OpenBench.config
import OpenBench.local_source
import OpenBench.utils

from OpenBench.models import *

def verify_workload(request, workload_type):

    assert workload_type in [ 'TEST', 'TUNE', 'DATAGEN' ]

    errors = []

    # FFA engines are tested with ffa_match.py, which plays SPRT and GAMES tests only
    if workload_type != 'TEST' and is_ffa_engine(request.POST.get('dev_engine', '')):
        errors.append('FFA engines support SPRT and GAMES tests only')

    # Datagen runs the engine's generate_training_data, which only the 4PC engines have
    if workload_type == 'DATAGEN' and engine_variant(request.POST.get('dev_engine', '')):
        errors.append('Engines of a 2-player variant support Tests and Tunes only')

    if workload_type == 'TEST':
        verify_test_creation(errors, request)
        dev  = collect_github_info(errors, request, 'dev')
        base = collect_github_info(errors, request, 'base')
        return errors, (dev, base)

    if workload_type == 'TUNE':
        verify_tune_creation(errors, request)
        engine = collect_github_info(errors, request, 'dev')
        return errors, engine

    if workload_type == 'DATAGEN':
        verify_datagen_creation(errors, request)
        dev  = collect_github_info(errors, request, 'dev')
        base = collect_github_info(errors, request, 'base')
        return errors, (dev, base)

def verify_test_creation(errors, request):

    verifications = [

        # Verify everything about the Dev Engine
        (verify_engine         , 'dev_engine', 'Dev Engine'),
        (verify_github_repo    , 'dev_repo'),
        (verify_network        , 'dev_network', 'Dev Network', 'dev_engine'),
        (verify_options        , 'dev_options', 'Threads', 'Dev Options'),
        (verify_options        , 'dev_options', 'Hash', 'Dev Options'),
        (verify_time_control   , 'dev_time_control', 'Dev Time Control'),

        # Verify everything about the Base Engine
        (verify_engine         , 'base_engine', 'Base Engine'),
        (verify_github_repo    , 'base_repo'),
        (verify_network        , 'base_network', 'Base Network', 'base_engine'),
        (verify_options        , 'base_options', 'Threads', 'Base Options'),
        (verify_options        , 'base_options', 'Hash', 'Base Options'),
        (verify_time_control   , 'base_time_control', 'Base Time Control'),
        (verify_same_kind_of_tc, 'dev_time_control', 'base_time_control'),
        (verify_ffa_same_tc    , 'dev_time_control', 'base_time_control'),
        (verify_same_variant   , 'dev_engine', 'base_engine'),

        # Verify everything about the Test Settings
        (verify_book           , 'book_name', 'Book'),
        (verify_upload_pgns    , 'upload_pgns', 'Upload PGNs'),
        (verify_test_mode      , 'test_mode'),
        (verify_sprt_bounds    , 'test_bounds'),
        (verify_sprt_conf      , 'test_confidence'),
        (verify_max_games      , 'test_max_games'),

        # Verify everything about the General Settings
        (verify_integer        , 'priority', 'Priority'),
        (verify_greater_than   , 'throughput', 'Throughput', 0),
        (verify_syzygy_field   , 'syzygy_wdl', 'Syzygy WDL'),
        (verify_arch_filter    , 'arch_filter'),
        (verify_cpu_exclude    , 'cpu_exclude'),

        # Verify everything about the Workload Settings
        (verify_integer        , 'workload_size', 'Workload Size'),
        (verify_greater_than   , 'workload_size', 'Workload Size', 0),

        # Verify the Scaling Mechanisms
        (verify_scale_method   , 'scale_method'),
        (verify_integer        , 'scale_nps', 'Scale NPS'),
        (verify_greater_than   , 'scale_nps', 'Scale NPS', 0),

        # Verify everything about the Adjudicaton Settings
        (verify_syzygy_field   , 'syzygy_adj', 'Syzygy Adjudication'),
        (verify_win_adj        , 'win_adj'),
        (verify_draw_adj       , 'draw_adj'),
    ]

    for verification in verifications:
        verification[0](errors, request, *verification[1:])

def verify_tune_creation(errors, request):

    verifications = [

        # Verify the SPSA raw inputs and methods
        (verify_spsa_inputs           , 'spsa_inputs'),
        (verify_spsa_reporting_type   , 'spsa_reporting_type', 'Reporting Method'),
        (verify_spsa_distribution_type, 'spsa_distribution_type', 'Distribution Method'),

        # Verify everything about the Engine
        (verify_engine                , 'dev_engine', 'Engine'),
        (verify_github_repo           , 'dev_repo'),
        (verify_network               , 'dev_network', 'Network', 'dev_engine'),
        (verify_options               , 'dev_options', 'Threads', 'Options'),
        (verify_options               , 'dev_options', 'Hash', 'Options'),
        (verify_time_control          , 'dev_time_control', 'Time Control'),

        # Verify everything about the Test Settings
        (verify_book                  , 'book_name', 'Book'),
        (verify_upload_pgns           , 'upload_pgns', 'Upload PGNs'),

        # Verify everything about the General Settings
        (verify_integer               , 'priority', 'Priority'),
        (verify_greater_than          , 'throughput', 'Throughput', 0),
        (verify_syzygy_field          , 'syzygy_wdl', 'Syzygy WDL'),
        (verify_arch_filter           , 'arch_filter'),
        (verify_cpu_exclude           , 'cpu_exclude'),

        # Verify the Scaling Mechanisms
        (verify_scale_method   , 'scale_method'),
        (verify_integer        , 'scale_nps', 'Scale NPS'),
        (verify_greater_than   , 'scale_nps', 'Scale NPS', 0),

        # Verify everything about the Adjudicaton Settings
        (verify_syzygy_field          , 'syzygy_adj', 'Syzygy Adjudication'),
        (verify_win_adj               , 'win_adj'),
        (verify_draw_adj              , 'draw_adj'),

        # Verify everything about the SPSA Settings
        (verify_float                 , 'spsa_alpha', 'SPSA A-Ratio'),
        (verify_float                 , 'spsa_alpha', 'SPSA Alpha'),
        (verify_float                 , 'spsa_gamma', 'SPSA Gamma'),
        (verify_integer               , 'spsa_iterations', 'SPSA Iterations'),
        (verify_integer               , 'spsa_pairs_per', 'SPSA Pairs-Per'),
        (verify_greater_than          , 'spsa_alpha', 'SPSA A-Ratio', 0.00),
        (verify_greater_than          , 'spsa_alpha', 'SPSA Alpha', 0.00),
        (verify_greater_than          , 'spsa_gamma', 'SPSA Gamma', 0.00),
        (verify_greater_than          , 'spsa_iterations', 'SPSA Iterations', 0),
        (verify_greater_than          , 'spsa_pairs_per', 'SPSA Pairs-Per', 0),
    ]

    for verification in verifications:
        verification[0](errors, request, *verification[1:])

def verify_datagen_creation(errors, request):

    verifications = [

        # Verify everything about the Dev Engine
        (verify_engine         , 'dev_engine', 'Dev Engine'),
        (verify_github_repo    , 'dev_repo'),
        (verify_network        , 'dev_network', 'Dev Network', 'dev_engine'),
        (verify_options        , 'dev_options', 'Threads', 'Dev Options'),
        (verify_options        , 'dev_options', 'Hash', 'Dev Options'),
        (verify_time_control   , 'dev_time_control', 'Dev Time Control'),

        # Verify everything about the Base Engine
        (verify_engine         , 'base_engine', 'Base Engine'),
        (verify_github_repo    , 'base_repo'),
        (verify_network        , 'base_network', 'Base Network', 'base_engine'),
        (verify_options        , 'base_options', 'Threads', 'Base Options'),
        (verify_options        , 'base_options', 'Hash', 'Base Options'),
        (verify_time_control   , 'base_time_control', 'Base Time Control'),

        # Verify everything about the Datagen Settings
        (verify_datagen_games  , 'datagen_max_games'),
        (verify_datagen_genfens, 'datagen_custom_genfens'),
        (verify_datagen_reverse, 'datagen_play_reverses'),
        (verify_datagen_book   , 'book_name', 'Book'),
        (verify_upload_pgns    , 'upload_pgns', 'Upload PGNs'),

        # 4PC Workers run the engine's own generate_training_data, see Client/datagen.py
        (verify_datagen_limit  , 'dev_time_control', 'Dev Time Control'),
        (verify_datagen_limit  , 'base_time_control', 'Base Time Control'),
        (verify_datagen_4pc    , 'datagen_play_reverses', 'upload_pgns'),

        # Verify everything about the General Settings
        (verify_integer        , 'priority', 'Priority'),
        (verify_greater_than   , 'throughput', 'Throughput', 0),
        (verify_syzygy_field   , 'syzygy_wdl', 'Syzygy WDL'),
        (verify_arch_filter    , 'arch_filter'),
        (verify_cpu_exclude    , 'cpu_exclude'),

        # Verify everything about the Workload Settings
        (verify_integer        , 'workload_size', 'Workload Size'),
        (verify_greater_than   , 'workload_size', 'Workload Size', 0),

        # Verify the Scaling Mechanisms
        (verify_scale_method   , 'scale_method'),
        (verify_integer        , 'scale_nps', 'Scale NPS'),
        (verify_greater_than   , 'scale_nps', 'Scale NPS', 0),

        # Verify everything about the Adjudicaton Settings
        (verify_syzygy_field   , 'syzygy_adj', 'Syzygy Adjudication'),
        (verify_win_adj        , 'win_adj'),
        (verify_draw_adj       , 'draw_adj'),
    ]

    for verification in verifications:
        verification[0](errors, request, *verification[1:])


def verify_integer(errors, request, field, field_name):
    try: int(request.POST[field])
    except: errors.append('"{0}" is not an Integer'.format(field_name))

def verify_float(errors, request, field, field_name):
    try: float(request.POST[field])
    except: errors.append('"{0}" is not a Float'.format(field_name))

def verify_greater_than(errors, request, field, field_name, value):
    try: assert float(request.POST[field]) > value
    except: errors.append('"{0}" is not greater than {1}'.format(field_name, value))

def verify_options(errors, request, field, option, field_name):
    try: assert int(OpenBench.utils.extract_option(request.POST[field], option)) >= 1
    except: errors.append('"{0}" needs to be at least 1 for {1}'.format(option, field_name))

def verify_engine(errors, request, field, field_name):
    try: assert EngineConfig.objects.filter(name=request.POST[field], enabled=True).exists()
    except: errors.append('{0} was not found in the configuration'.format(field_name))

def verify_book(errors, request, field, field_name):
    try: assert Book.objects.filter(name=request.POST[field], enabled=True).exists()
    except: errors.append('{0} was not found in the configuration'.format(field_name))

def verify_time_control(errors, request, field, field_name):

    try: time_control = OpenBench.utils.TimeControl.parse(request.POST[field])
    except: return errors.append('{0} is not parsable'.format(field_name))

    # The 4pc_arena match runner only plays Fischer and sudden death clocks
    if OpenBench.utils.TimeControl.control_type(time_control) == OpenBench.utils.TimeControl.CYCLIC:
        errors.append('{0} cannot be cyclic (moves/time) with the 4pc_arena match runner'.format(field_name))

def verify_same_kind_of_tc(errors, request, dev_field, base_field):

    # Time or node odds are allowed, but the 4pc_arena match runner can only give
    # the two engines limits of the same kind, ie both clocks or both fixed nodes
    try:
        dev_type  = OpenBench.utils.TimeControl.control_type(OpenBench.utils.TimeControl.parse(request.POST[dev_field]))
        base_type = OpenBench.utils.TimeControl.control_type(OpenBench.utils.TimeControl.parse(request.POST[base_field]))
        if dev_type != base_type:
            errors.append('Dev and Base must use the same kind of Time Control with the 4pc_arena match runner')
    except: pass # Unparsable time controls are reported by verify_time_control()

def is_ffa_engine(name):
    config = EngineConfig.objects.filter(name=name).first()
    return bool(config and config.ffa)

def verify_ffa_same_tc(errors, request, dev_field, base_field):

    # Dev and Base are both FFA engines or both Teams engines
    dev_ffa  = is_ffa_engine(request.POST.get('dev_engine', ''))
    base_ffa = is_ffa_engine(request.POST.get('base_engine', ''))
    if dev_ffa != base_ffa:
        errors.append('Dev and Base must both be FFA engines, or both Teams engines')
        return

    # FFA tests use the engine repo's ffa_match.py, which plays every seat at one time control
    if dev_ffa and request.POST[dev_field] != request.POST[base_field]:
        errors.append('FFA tests need the same Time Control for Dev and Base')

def engine_variant(name):
    config = EngineConfig.objects.filter(name=name).first()
    return config.variant if config else ''

def verify_same_variant(errors, request, dev_field, base_field):

    # A test is played by one runner: match.py for 4PC engines, or the variant's fastchess
    dev_variant  = engine_variant(request.POST.get(dev_field, ''))
    base_variant = engine_variant(request.POST.get(base_field, ''))
    if dev_variant != base_variant:
        errors.append('Dev and Base must be engines of the same variant')

def verify_win_adj(errors, request, field):
    try:
        if (content := request.POST[field]) == 'None': return
        engine = request.POST.get('dev_engine', '')
        if not engine_variant(engine) and not is_ffa_engine(engine):
            if not re.fullmatch(r'movecount=[1-9]\d* score=[1-9]\d*', content):
                errors.append('Teams resignation requires positive movecount and score, or "None".')
            return
        assert re.match('movecount=[0-9]+ score=[0-9]+', content)
    except: errors.append('Invalid Win Adjudication Setting. Try "None"?')

def verify_draw_adj(errors, request, field):
    try:
        if (content := request.POST[field]) == 'None': return
        assert re.match('movenumber=[0-9]+ movecount=[0-9]+ score=[0-9]+', content)
    except: errors.append('Invalid Draw Adjudication Setting. Try "None"?')

def verify_github_repo(errors, request, field):

    # Local sources are checked against the Engine's source in collect_local_info()
    if OpenBench.local_source.is_local(request.POST.get(field, '')):
        return

    pattern = r'^https:\/\/github\.com\/[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+\/?$'
    try: assert re.match(pattern, request.POST[field])
    except: errors.append('Sources must be found on https://github.com/<User>/<Repo>')

def verify_network(errors, request, field, field_name, engine_field):
    try:
        if request.POST[field] == '': return
        Network.objects.get(engine=request.POST[engine_field], sha256=request.POST[field])
    except: errors.append('Unknown Network Provided for {0}'.format(field_name))

def verify_test_mode(errors, request, field):
    try: assert request.POST[field] in ['SPRT', 'GAMES']
    except: errors.append('Unknown Test Mode')

def verify_sprt_bounds(errors, request, field):
    try:
        if request.POST['test_mode'] != 'SPRT': return
        pattern = r'^\[(-?\d+(?:\.\d+)?), (-?\d+(?:\.\d+)?)\]$'
        match   = re.match(pattern, request.POST['test_bounds'])
        assert float(match.group(1)) < float(match.group(2))
    except: errors.append('SPRT Bounds must be formatted as [float1, float2]')

def verify_sprt_conf(errors, request, field):
    try:
        if request.POST['test_mode'] != 'SPRT': return
        pattern = r'^\[(-?\d+(?:\.\d+)?), (-?\d+(?:\.\d+)?)\]$'
        match   = re.match(pattern, request.POST['test_confidence'])
        assert 0.00 < float(match.group(1)) < 1.00
        assert 0.00 < float(match.group(2)) < 1.00
    except: errors.append('Confidence Bounds must be formatted as [float1, float2], within (0.00, 1.00)')

def verify_max_games(errors, request, field):
    try:
        if request.POST['test_mode'] == 'SPRT':
            value = request.POST['test_max_games'].strip()
            if value in ('', 'N/A'): return
            assert int(value) > 0
        elif request.POST['test_mode'] == 'GAMES':
            assert int(request.POST['test_max_games']) > 0
    except: errors.append('Max Games must be a positive integer (blank or N/A for uncapped SPRTs)')

def verify_syzygy_field(errors, request, field, field_name):
    candidates = ['OPTIONAL', 'DISABLED', '3-MAN', '4-MAN', '5-MAN', '6-MAN', '7-MAN']
    try: assert request.POST[field] in candidates
    except: errors.append('%s must be in %s' % (field_name, ', '.join(candidates)))

def verify_spsa_inputs(errors, request, field):

    try:

        if not (lines := request.POST[field].split('\n')):
            errors.append('No Parameters Provided')

        for line in lines:
            name, data_type, value, minimum, maximum, c, r = line.split(',')

            if data_type.strip() not in [ 'int', 'float' ]:
                errors.append('Datatype must be int for float, for %s' % (name))

            if float(minimum) > float(maximum):
                errors.append('Max does not exceed Min, for %s' % (name))

            if not (float(minimum) <= float(value) <= float(maximum)):
                errors.append('Value must be within [Min, Max], for %s' % (name))

            if data_type.strip() == 'float' and float(c) <= 0.00:
                errors.append('C for floats must be > 0.00, for %s' % (name))

            if float(r) <= 0.00:
                errors.append('R must be > 0.00, for %s' % (name))

    except:
        traceback.print_exc()
        errors.append('Malformed SPSA Input')

def verify_spsa_reporting_type(errors, request, field, field_name):
    candidates = ['BULK', 'BATCHED']
    try: assert request.POST[field] in candidates
    except: errors.append('%s must be in %s' % (field_name, ', '.join(candidates)))

def verify_spsa_distribution_type(errors, request, field, field_name):
    candidates = ['SINGLE', 'MULTIPLE']
    try: assert request.POST[field] in candidates
    except: errors.append('%s must be in %s' % (field_name, ', '.join(candidates)))

def verify_upload_pgns(errors, request, field, field_name):
    try: request.POST[field] in ['FALSE', 'COMPACT', 'VERBOSE']
    except: errors.append('"%s" must be FALSE, COMPACT, or VERBOSE' % (field_name))

def verify_datagen_games(errors, request, field):
    try: assert int(request.POST[field]) > 0
    except: errors.append('Data Generation must last for at least one game')

def verify_datagen_genfens(errors, request, field):
    try: assert '"' not in request.POST[field]
    except: errors.append('Quotes are not allowed in genfens args')

def verify_datagen_reverse(errors, request, field):
    try: assert request.POST[field] in ['YES', 'NO']
    except: errors.append('Play Reverses must either be YES or NO')

def verify_datagen_book(errors, request, field, field_name):
    try:
        if request.POST[field] == 'NONE': return
        assert Book.objects.filter(name=request.POST[field], enabled=True).exists()
    except: errors.append('{0} was neither NONE nor found in the configuration'.format(field_name))

def verify_datagen_limit(errors, request, field, field_name):

    # generate_training_data searches a fixed number of nodes, or to a fixed depth
    try: time_control = OpenBench.utils.TimeControl.parse(request.POST[field])
    except: return # Already reported by verify_time_control()

    fixed = [OpenBench.utils.TimeControl.FIXED_NODES, OpenBench.utils.TimeControl.FIXED_DEPTH]
    if OpenBench.utils.TimeControl.control_type(time_control) not in fixed:
        errors.append('{0} must be N=<nodes> or D=<depth> for 4PC Data Generation'.format(field_name))

def verify_datagen_4pc(errors, request, reverses_field, pgns_field):

    # Every game starts from its own random opening, and the data stays on the Workers
    if request.POST.get(reverses_field) == 'YES':
        errors.append('Play Reverses must be NO for 4PC Data Generation')
    if request.POST.get(pgns_field, 'FALSE') != 'FALSE':
        errors.append('Upload PGNs must be FALSE for 4PC Data Generation, as the data stays on the Workers')

def verify_scale_method(errors, request, field):
    try: assert(request.POST[field] in Test.ScaleMethod)
    except:
        choices = [f[0] for f in Test.ScaleMethod.choices]
        errors.append('Unknown Scale Method. Expected one of {%s}.' % (', '.join(choices)))

def verify_arch_filter(errors, request, field):

    # As in Fishtest: an empty filter is no filter, and any other must be a valid
    # regex that allows at least one of the ISAs that Machines may report
    arch_filter = request.POST.get(field, '').strip()
    if not arch_filter:
        return

    max_length = Test._meta.get_field('arch_filter').max_length
    if len(arch_filter) > max_length:
        return errors.append('Arch Filter must be at most %d characters' % (max_length))

    try: re.compile(arch_filter)
    except re.error as error:
        return errors.append('Invalid Arch Filter: %s' % (error))

    if not OpenBench.utils.arch_filter_arches(arch_filter):
        errors.append('Arch Filter %s has no compatible arches' % (arch_filter))

def verify_cpu_exclude(errors, request, field):

    # An empty value excludes nobody, and any other must be a valid regex
    cpu_exclude = request.POST.get(field, '').strip()
    if not cpu_exclude:
        return

    max_length = Test._meta.get_field('cpu_exclude').max_length
    if len(cpu_exclude) > max_length:
        return errors.append('Excluded CPUs must be at most %d characters' % (max_length))

    try: re.compile(cpu_exclude)
    except re.error as error:
        errors.append('Invalid Excluded CPUs regex: %s' % (error))


def collect_github_info(errors, request, field):

    # Get branch name / commit sha / tag, and the API path for it
    branch = request.POST['{0}_branch'.format(field)]
    bysha  = bool(re.search('^[0-9a-fA-F]{40}$', branch))

    # Engines kept in a git repository on this machine are resolved with git, not Github
    config = EngineConfig.objects.filter(name=request.POST['%s_engine' % (field)]).first()
    if config and OpenBench.local_source.is_local(config.source):
        return collect_local_info(errors, request, field, config, branch)

    # All API requests will share this common path. Some engines are private.
    base    = request.POST['%s_repo' % (field)].replace('github.com', 'api.github.com/repos')
    engine  = request.POST['%s_engine' % (field)]
    private = EngineConfig.objects.filter(name=engine).values_list('private', flat=True).first()
    headers = {}

    ## Step 1: Verify the target of the API requests

    # Private engines must have a token stored in credentials.enginename
    if private and not (headers := OpenBench.utils.read_git_credentials(engine)):
        errors.append('Server does not have access tokens for this engine')
        return

    # Do not allow private engines to use forked repos ( We don't have a token! )
    if requests_illegal_fork(request, field):
        errors.append('Forked Repositories are not allowed for Private engines')
        return

    # Avoid leaking our credentials to other websites
    if not base.startswith('https://api.github.com/'):
        errors.append('OpenBench may only reach Github\'s API')
        return

    ## Step 2: Connect to the Github API for the given Branch or Commit SHA.
    ## - Parse the most recent commit message for a bench, unless one was supplied.
    ## - We will translate any branch name into a commit SHA for later use
    ## - Construct the URL to download the source code from Github into a .zip file.

    try: # Fetch data from the Github API

        # Lookup branch or commit sha, but will fail for tags
        url  = OpenBench.utils.path_join(base, 'commits' if bysha else 'branches', branch)
        data = requests.get(url, headers=headers).json()

        # Check to see if the branch name was actually a tag name
        if not bysha and 'commit' not in data:
            url  = OpenBench.utils.path_join(base, 'commits', branch)
            data = requests.get(url, headers=headers).json()

        # Actual branches have to go one layer deeper
        elif not bysha: data = data['commit']

        # Check that all the data we need going forward is present
        assert 'message' in data['commit'] and 'sha' in data

    except: # Unable to find for whatever reason
        traceback.print_exc()
        errors.append('%s could not be found' % (branch or 'Branch'))
        return

    # Extract the bench from the web form, or from the commit message
    if not (bench := determine_bench(request, field, data['commit']['message'])):
        errors.append('Unable to parse a Bench for %s' % (branch))
        return

    info = request.POST.get('info', '')
    source = OpenBench.utils.path_join(base, 'zipball', data['sha'])
    return (source, branch, data['sha'], bench, info)

def collect_local_info(errors, request, field, config, branch):

    # The repo field must name the Engine's own local source; nothing else is reachable
    if request.POST['%s_repo' % (field)].rstrip('/') != config.source.rstrip('/'):
        errors.append('%s must use the Engine\'s source, %s' % (field.capitalize(), config.source))
        return

    try:
        sha, message = OpenBench.local_source.resolve(config.source, branch)
    except Exception:
        traceback.print_exc()
        errors.append('%s could not be found' % (branch or 'Branch'))
        return

    if not (bench := determine_bench(request, field, message)):
        errors.append('Unable to parse a Bench for %s' % (branch))
        return

    info   = request.POST.get('info', '')
    source = OpenBench.local_source.download_path(config.name, sha)
    return (source, branch, sha, bench, info)

def requests_illegal_fork(request, field):

    # Strip trailing '/'s for sanity
    config  = EngineConfig.objects.filter(name=request.POST['%s_engine' % (field)]).first()
    eng_src = config.source.rstrip('/')
    tar_src = request.POST['%s_repo' % (field)].rstrip('/')

    # Illegal if sources do not match for Private engines
    return config.private and eng_src != tar_src

def determine_bench(request, field, message):

    # Use the provided bench if possible
    try: return int(request.POST['{0}_bench'.format(field)])
    except: pass

    # Fallback to try to parse the Bench from the commit
    try:
        benches = re.findall('(?:BENCH|NODES)[ :=]+([0-9,]+)', message, re.IGNORECASE)
        return int(benches[-1].replace(',', ''))
    except: return None

def strip_message(message):
    lines = message.strip().split("\n")
    bench_search = re.compile(r"(^|\s)[Bb]ench[ :]+([1-9]\d{5,7})(?!\d)")
    for i, line in enumerate(reversed(lines)):
        new_line, n = bench_search.subn("", line)
        if n:
            lines[-i - 1] = new_line
            break
    s = "\n".join(lines)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n+", r"\n", s)
    return s.rstrip()
