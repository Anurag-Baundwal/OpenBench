"""Exercise the OpenBench Teams runner without starting engines or contacting the server."""

import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Client'))

import match
import worker


class TeamsResignationTests(unittest.TestCase):
    def test_worker_preset(self):
        presets = json.loads((ROOT / 'Engines/stockfish_4pc.json').read_text())['test_presets']
        test = dict(presets['default'], type='SPRT')
        config = SimpleNamespace(workload={'test': test})
        self.assertEqual(test['draw_adj'], 'None')
        for mode in ('GAMES', 'SPRT'):
            test['type'] = mode
            self.assertEqual(worker.MatchRunner.resignation_settings(config), ['--resign', '800', '8'])
        for mode in ('SPSA', 'DATAGEN'):
            test['type'] = mode
            self.assertEqual(worker.MatchRunner.resignation_settings(config), [])
        test.update(type='GAMES', win_adj='None')
        self.assertEqual(worker.MatchRunner.resignation_settings(config), [])

    def test_one_sided_streak(self):
        for team, opponent in [('ry', 'bg'), ('bg', 'ry')]:
            streaks = {}
            for _ in range(7):
                self.assertIsNone(match.resignation_result(
                    streaks, team, {'type': 'cp', 'value': -800}, (800, 8)))
                self.assertIsNone(match.resignation_result(streaks, opponent, None, (800, 8)))
            self.assertEqual(match.resignation_result(
                streaks, team, {'type': 'mate', 'value': -2}, (800, 8)), opponent + '_win')

    def test_reset(self):
        for score in [None, {}, {'type': 'mate', 'value': 0}, {'type': 'mate', 'value': 3},
                      {'type': 'cp', 'value': -799}, {'type': 'cp', 'value': 1000}]:
            streaks = {'ry': 7, 'bg': 3}
            self.assertIsNone(match.resignation_result(streaks, 'ry', score, (800, 8)))
            self.assertEqual(streaks, {'ry': 0, 'bg': 3})

    def play(self, dev, reply, rule=(800, 1)):
        config = match.MatchConfig(None, None, None, 'nodes', 1000, 0, 0, 5, 0, 2,
                                   0, [], 1, False, resign=rule)
        task = match.GameTask(1, dev, match.StartPosition(None, [], 'startpos'))
        engines = SimpleNamespace(engine1=Mock(), engine2=Mock(), arbiter=None)
        red, blue = (engines.engine1, engines.engine2) if dev == 'ry' else (engines.engine2, engines.engine1)
        red.search.return_value = match.SearchResult('e2e3', {'score': {'type': 'cp', 'value': -800}}, 10)
        blue.search.return_value = reply
        game = match.play_game(config, task, threading.Event(), match.ActiveEngines(), engines)
        self.assertEqual(blue.search.call_args.args[2], 'go depth 1' if rule else 'go nodes 1000 silent')
        return game

    def test_pair_reporting(self):
        stats = dict(games={}, trinomial=[0]*3, pentanomial=[0]*5, crashes=0, timelosses=0, illegals=0)
        for dev in ('bg', 'ry'):
            game = self.play(dev, match.SearchResult('b7c7', {}, 10))
            self.assertEqual(game['termination'], 'adjudication')
            self.assertEqual(game['moves'], ['e2e3'])
            self.assertEqual(game['result'], 'bg_win')
            self.assertEqual(game['engine1_score'], float(dev == 'bg'))
            self.assertEqual(match.pgn4_termination(game), 'Win by adjudication')
            self.assertIsNone(match.pgn4_terminal_marker(game))
            worker.MatchRunner.update_results(stats, match.finished_game_line(game, 'dev', 'base'))
        self.assertEqual(stats['trinomial'], [1, 0, 1])
        self.assertEqual(stats['pentanomial'], [0, 0, 1, 0, 0])
        self.assertEqual(stats['crashes'] + stats['timelosses'] + stats['illegals'], 0)

    def test_natural_result_and_illegal_move_take_priority(self):
        for result in ('ry_win', 'draw'):
            game = self.play('ry', match.SearchResult(None, {}, 0, result=result))
            self.assertEqual(game['result'], result)
            self.assertEqual(game['termination'], 'engine_reported_result')
        game = self.play('ry', match.SearchResult(None, {}, 0, position_error='illegal move'))
        self.assertEqual(game['termination'], 'engine1_illegal_move')

    def test_disabled(self):
        game = self.play('ry', match.SearchResult('b7c7', {}, 10), rule=None)
        self.assertEqual(game['termination'], 'max_plies')


if __name__ == '__main__':
    unittest.main()
