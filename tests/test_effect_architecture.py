"""Keep card effects in content modules and one interpreter."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guild-server'))

from guild_content import CARDS, _CONTENT, cards_for_mode  # noqa: E402
from guild_engine import Engine  # noqa: E402
from inspect import getsource  # noqa: E402

SERVER = ROOT / 'guild-server'


def configured_ops():
    data = _CONTENT
    found = set()

    def visit(value):
        if isinstance(value, dict):
            if isinstance(value.get('op'), str):
                found.add(value['op'])
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    for key in ('cards', 'card_prints', 'achievements', 'heroes', 'prologues', 'quests'):
        visit(data.get(key, {}))
    return found


class EffectArchitecture(unittest.TestCase):
    def test_every_configured_op_is_interpreted_once(self):
        source = getsource(Engine._execute_step) + getsource(Engine._execute_choice_step)
        missing = sorted(op for op in configured_ops() if op not in source)
        self.assertEqual(missing, [])
        owners = [cls.__name__ for cls in Engine.__mro__
                  if '_execute_step' in cls.__dict__ or '_execute_choice_step' in cls.__dict__]
        self.assertEqual(owners, ['Engine'])

    def test_content_modules_are_split_and_complete(self):
        manifest = json.loads((SERVER / 'content/manifest.json').read_text(encoding='utf-8'))
        modules = manifest['modules']
        self.assertGreaterEqual(len(modules), 8)
        keys = set()
        for filename in modules:
            module = json.loads((SERVER / 'content' / filename).read_text(encoding='utf-8'))
            self.assertFalse(keys & set(module), filename)
            keys.update(module)
        self.assertFalse((SERVER / 'guild_content.json').exists())
        self.assertTrue({'cards', 'heroes', 'achievements', 'quests', 'tiles'} <= keys)

    def test_rule_layers_are_collapsed(self):
        self.assertEqual([cls.__name__ for cls in Engine.__mro__], ['Engine', 'object'])
        self.assertIn('_execute_step', Engine.__dict__)
        self.assertIn('_execute_choice_step', Engine.__dict__)
        for filename in ('guild_full_rules.py', 'guild_variant_rules.py',
                         'guild_hero_rules.py', 'guild_resolution.py'):
            self.assertFalse((SERVER / filename).exists(), filename)

    def test_configured_ops_have_no_card_specific_names(self):
        forbidden = ('screenshot_', 'siren_', 'melissa_', 'pen_', 'ruby_', 'vee_',
                     'chris_', 'horn_', 'lazy_', 'hero_')
        bad = sorted(op for op in configured_ops() if op.startswith(forbidden))
        self.assertEqual(bad, [])

    def test_mode_tables_are_complete_and_isolated(self):
        default = cards_for_mode(CARDS, {})
        solo = cards_for_mode(CARDS, {'solo': True})
        labyrinth = cards_for_mode(CARDS, {'labyrinth_events': True})
        self.assertEqual(set(default), set(CARDS))
        self.assertEqual(set(solo), set(CARDS))
        self.assertEqual(set(labyrinth), set(CARDS))
        self.assertNotEqual(default[53]['source'], solo[53]['source'])
        solo[53]['source'] = '__mutated__'
        self.assertNotEqual(solo[53]['source'], cards_for_mode(CARDS, {'solo': True})[53]['source'])
        self.assertNotEqual(CARDS[53]['source'], '__mutated__')


if __name__ == '__main__':
    unittest.main()
