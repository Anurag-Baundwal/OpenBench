"""Check the two-player presets against the actual worker command builder."""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Client'))

from worker import FastchessRunner


def workload(engine, book=None):
    engines = ROOT / 'Engines'
    settings = json.loads((engines / (engine + '.json')).read_text())
    variants = json.loads((ROOT / 'Config/config.json').read_text())['variants']
    presets = settings['test_presets']
    preset = {**presets['default'], **presets['STC']}
    side = dict(engine=engine, options=preset['both_options'], time_control=preset['both_time_control'])
    test = dict(id=1, type='SPRT', dev=side, base=side, variant=settings['variant'],
                book={'name': book or preset['book_name']}, book_index=1, book_seed=17,
                win_adj=preset['win_adj'], draw_adj=preset['draw_adj'])
    return SimpleNamespace(workload={
        'test': test, 'result': {'id': 1}, 'runner': variants[test['variant']]['runner'],
        'distribution': {'rounds-per-runner': 2, 'concurrency-per': 1},
    })


class FastchessTests(unittest.TestCase):
    def test_paired_openings(self):
        for engine, book, variant in [('Stockfish', None, 'standard'),
                                      ('Stockfish', 'FRC.epd', 'fischerandom'),
                                      ('duckfish', None, 'duck960')]:
            with self.subTest(engine=engine, book=book):
                config = workload(engine, book)
                self.assertTrue(FastchessRunner.is_variant(config))
                args = FastchessRunner.command(config, 'fastchess', 'dev', 'base', 1, 0, 0)
                self.assertEqual(args[args.index('-variant') + 1], variant)
                self.assertEqual(args[args.index('-games') + 1], '2')
                self.assertIn('-repeat', args)
                self.assertIn('format=epd', args)
                if engine == 'Stockfish' and book is None:
                    name = config.workload['test']['book']['name']
                    self.assertTrue((ROOT / 'Books' / (name + '.json')).is_file())
