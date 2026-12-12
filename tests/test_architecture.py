from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'guild-server'))

from guild_content import ACHIEVEMENTS, CARDS
from guild_engine import Engine
from guild_replay import ReplayRecorder, ReplayStore


def make_engine(*heroes, **options):
    players = [dict(id=i, name=str(i), hero=hero) for i, hero in enumerate(heroes)]
    engine = Engine(players, seed=18, options=dict(options, setup_draft=False, start_player=0))
    engine.state.update(phase='action', turn=0, pending=None, effects=[])
    return engine


class MatchRules(unittest.TestCase):
    def test_setup_draft_is_off_unless_enabled(self):
        players = [dict(id=0, name='A', hero='bai_white'), dict(id=1, name='B', hero='alicia_white')]
        self.assertEqual(Engine(players, seed=18).state['phase'], 'research')
        self.assertEqual(Engine(players, seed=18, options={'setup_draft': True}).state['phase'], 'draft')

    def test_test_mode_adds_an_event_to_the_requesting_players_hand_only(self):
        normal = make_engine('bai_white', 'alicia_white')
        action = dict(type='test_add_card', card=38, player_id=0)
        with self.assertRaisesRegex(ValueError, '未开启测试模式'):
            normal.apply(1, action)

        match = make_engine('bai_white', 'alicia_white', test_mode=True)
        before = match.export()['state']
        with self.assertRaises(ValueError):
            match.apply(1, dict(action, card='38'))
        with self.assertRaises(ValueError):
            match.apply(1, dict(action, card=99999))
        self.assertEqual(match.export()['state'], before)

        match.apply(1, action)
        self.assertEqual(match._player(1)['hand'], before['players'][1]['hand'] + [38])
        self.assertEqual(match._player(0)['hand'], before['players'][0]['hand'])
        self.assertEqual(match._player(1)['gold'], before['players'][1]['gold'])
        self.assertEqual(match.state['deck'], before['deck'])
        self.assertEqual(match.state['turn'], before['turn'])
        self.assertNotIn('hand', match.view(0)['players'][1])
    def test_test_mode_grants_resources_and_markers_without_spending_a_turn(self):
        normal = make_engine('bai_white', 'alicia_white')
        request = dict(type='test_grant', resource='gold', amount=25)
        with self.assertRaisesRegex(ValueError, '未开启测试模式'):
            normal.apply(1, request)
        self.assertNotIn('test_grants', normal.view(0))

        match = make_engine('bai_white', 'alicia_white', test_mode=True)
        before = match.export()['state']
        controls = match.view(1)['test_grants']
        self.assertNotIn('test_grants', match.view(None))
        for invalid in (dict(amount=-1), dict(amount=True), dict(amount=controls['maximum'] + 1),
                        dict(amount=1.5), dict(resource='civ'), dict(resource=['gold'])):
            with self.assertRaises(ValueError):
                match.apply(1, dict(request, **invalid))
        self.assertEqual(match.export()['state'], before)

        for key, amount in [('gold', 25), ('strength', 6), ('tag:scrap', 3), ('wisdom', 2)]:
            match.apply(1, dict(request, resource=key, amount=amount))

        player = match._player(1)
        self.assertEqual(player['gold'], before['players'][1]['gold'] + 25)
        self.assertEqual(player['strength'], before['players'][1]['strength'] + 6)
        self.assertEqual(player['tags'], before['players'][1]['tags'] + ['scrap'] * 3)
        self.assertEqual(player['wisdom'], before['players'][1]['wisdom'] + 2)
        self.assertEqual(match._player(0), before['players'][0])
        self.assertEqual(match.state['turn'], before['turn'])

    def test_quest_settlement_publishes_rewards_after_manual_or_timed_pass(self):
        from guild_clock import advance
        from guild_network import _encode

        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                engine = make_engine('bai_white', 'alicia_white', guild_board=True,
                                     action_timer=automatic)
                engine.state['round'] = 4
                engine.state['quests'][0] = dict(card=19, done=False)
                engine.apply(0, dict(type='pass'))
                if automatic:
                    clock = engine.state['_clock']
                    clock['players']['1'].update(base=0, reserve=0)
                    self.assertTrue(advance(engine, now=clock['stamp']))
                else:
                    engine.apply(1, dict(type='pass'))

                self.assertEqual(engine.state['round'], 5)
                self.assertTrue(engine.state['quests'][0]['done'])
                self.assertEqual([p['contribution'] for p in engine.state['players']], [1, 1])
                for seat in (0, 1, None):
                    game = engine.view(seat)
                    report = game['quest_report']
                    self.assertEqual(report['round'], 4)
                    self.assertEqual([item['reward'] for item in report['items']], ['金币+3', '金币+3'])
                    self.assertTrue(_encode(dict(type='snapshot', game=game)))

    def test_necromancer_army_scores_printed_strength_payment_icons(self):
        engine = make_engine('bai_white', solo=True)
        player = engine.state['players'][0]
        player.update(gold=200, strength=0, hand=[6, 20, 81, 5, 214])
        for card_id in (6, 20, 81, 5):
            engine._play(player, dict(type='play', card=card_id, strength=0))
            engine._drain_effects()

        army = engine.cards[20]
        self.assertEqual(army['point'], 0)
        self.assertEqual(engine._points(player, army), 6)
        engine._flip(engine._source(player, player['played'].index(81)))
        self.assertEqual(engine._points(player, army), 4)
        engine._finish()
        self.assertEqual(engine.state['phase'], 'finished')
        self.assertEqual(engine.score_breakdown(0)['cards'], 6)

    def test_creating_and_restoring_mode_prints_keeps_other_matches_isolated(self):
        card = next(key for key, data in CARDS.items()
                    if data.get('printed_code') == 'D-002' and not data.get('archived_print'))
        original_print = deepcopy(CARDS[card])
        multiplayer = make_engine('bai_white', 'alicia_white')
        player = multiplayer.state['players'][0]
        player['played'] = [card] * 21
        solo = make_engine('bai_white', solo=True)
        self.assertEqual(multiplayer._points(player, multiplayer.cards[card]), 7)
        self.assertEqual(solo._points(player, solo.cards[card]), 6)
        restored = Engine.restore(multiplayer.export())
        self.assertEqual(restored._points(player, restored.cards[card]), 7)
        self.assertEqual(solo._points(player, solo.cards[card]), 6)
        self.assertEqual(CARDS[card], original_print)

    def test_development_preview_quotes_the_same_festival_spend_as_execution(self):
        engine = make_engine('bai_white', 'alicia_white', forest=True)
        player = engine.state['players'][0]
        player.update(gold=15, strength=0, festival_tokens=4)
        preview = engine.view(0)['players'][0]['action_previews']['development']
        self.assertNotIn('action_previews', engine.view(None)['players'][0])
        self.assertNotIn('action_previews', engine.view(1)['players'][0])
        self.assertNotIn('gold,strength', preview['standard'])
        self.assertNotIn('gold,strength', preview['festival'])
        quote = preview['festival']['strength,gold']
        self.assertEqual(quote['festival'], dict(strength=3, gold=1))
        engine.apply(0, dict(type='develop', slots=['strength', 'gold'], festival=quote['festival']))
        self.assertEqual(engine.state['players'][0]['developed'], ['strength', 'gold'])
        self.assertEqual(engine.state['players'][0]['festival_tokens'], 0)

    def test_achievement_preview_checks_gold_and_extra_cost_together(self):
        engine = make_engine('bai_white', 'alicia_white')
        player = engine.state['players'][0]
        player.update(gold=10, strength=1)
        card = dict(price=10, can_trans=True, costs={'gold': 5}, effect={})
        with patch.dict(ACHIEVEMENTS, {'test-cost': card}):
            engine.state['public_achievements'] = ['test-cost']
            preview = engine.view(0)['players'][0]['action_previews']['achievements']
            quotes = preview['public']['test-cost']
            self.assertIn('error', quotes[0])
            self.assertEqual(quotes[1], dict(gold=10, strength=1))
            action = dict(type='achievement', id='test-cost', public=True)
            with self.assertRaises(ValueError):
                engine.apply(0, action)
            engine.apply(0, dict(action, strength=1))
        self.assertIn('test-cost', engine.state['players'][0]['earned_achievements'])


class ReplayRecording(unittest.TestCase):
    def test_ordered_detached_snapshots_and_release_on_finish(self):
        engine = make_engine('bai_white', 'alicia_white')
        player = engine.state['players'][0]
        player['hand'] = [5]
        with TemporaryDirectory() as folder:
            store = ReplayStore(folder)
            recorder = ReplayRecorder(store)
            try:
                ident = recorder.start('test match', engine)
                player['hand'] = [7]
                recorder.append(ident, engine, 'second')
                player['hand'] = [9]
            finally:
                recorder.close()

            self.assertEqual(store.public_read(ident)['count'], 0)
            self.assertFalse(store.summaries()[0]['preview']['finished'])
            with self.assertRaises(FileNotFoundError):
                store.public_read(ident, 0)

            recorder = ReplayRecorder(store)
            try:
                engine._finish()
                recorder.append(ident, engine, 'finished')
            finally:
                recorder.close()

            self.assertEqual(store.public_read(ident)['count'], 3)
            steps = [store.public_read(ident, index) for index in range(3)]
            self.assertEqual([step['game']['players'][0]['hand'] for step in steps], [[5], [7], [9]])
            self.assertEqual(store.summaries()[0]['status'], '已结束')

    def test_disk_failure_in_one_replay_does_not_stop_other_recordings(self):
        engine = make_engine('bai_white', 'alicia_white')
        with TemporaryDirectory() as folder:
            store = ReplayStore(folder)
            write = store.append

            def fail_one_step(ident, snapshot, label, player, recorded_at):
                if label == 'disk failure':
                    raise OSError('test disk error')
                write(ident, snapshot, label, player, recorded_at)

            with patch.object(store, 'append', side_effect=fail_one_step), self.assertLogs(level='ERROR'):
                recorder = ReplayRecorder(store)
                try:
                    broken = recorder.start('broken', engine)
                    recorder.append(broken, engine, 'disk failure')
                    recorder.finish(broken)
                    intact = recorder.start('intact', engine)
                    recorder.finish(intact)
                finally:
                    recorder.close()

            self.assertEqual(store.public_read(broken)['status'], '已中断')
            self.assertEqual(store.public_read(intact, 0)['label'], '对局开始')

    def test_full_writer_queue_does_not_publish_an_active_match(self):
        engine = make_engine('bai_white', 'alicia_white')
        with TemporaryDirectory() as folder:
            store = ReplayStore(folder)
            start = store.start
            allow_disk_write = Event()

            def slow_start(*args):
                if not allow_disk_write.wait(timeout=5):
                    raise OSError('timed out waiting for test')
                start(*args)

            with patch.object(store, 'start', side_effect=slow_start), self.assertLogs(level='ERROR'):
                recorder = ReplayRecorder(store)
                recorder.slots = BoundedSemaphore(1)
                try:
                    ident = recorder.start('still active', engine)
                    recorder.append(ident, engine, 'queue filled')
                finally:
                    allow_disk_write.set()
                    recorder.close()

            self.assertEqual(store.public_read(ident)['status'], '进行中')
            with self.assertRaises(FileNotFoundError):
                store.public_read(ident, 0)
