import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError
from service.scenario import load_steps, play


class OperatorWorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'operating.sqlite3'
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def test_shift_runs_against_an_empty_database_with_audited_rejection(self):
        steps = load_steps('fixtures/demo.json')
        report = play(self.app, steps)
        self.assertEqual(report['passed'], len(steps))
        self.assertEqual(len(self.app.recent_actions()), len(steps) - 1)

    def test_snapshot_and_incident_sequences_persist_after_reopen(self):
        play(self.app, load_steps('fixtures/demo.json'))
        reopened = Application(self.path, workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        answer, replayed = reopened.dispatch('route-cemetery-access', {'plot': 'cedar-9', 'route': [[5, 10], [20, 10]]})
        self.assertFalse(replayed)
        self.assertEqual((answer['version'], answer['incident_sequence']), (3, 2))
        self.assertTrue(reopened.storage.ready())

    def test_upstream_fixture_can_be_delivered_twice_without_new_records(self):
        original = json.loads(Path('fixtures/cedar-plot-survey.json').read_text())
        first, _ = self.app.dispatch('stage-plot-survey', original)
        again, _ = self.app.dispatch('stage-plot-survey', original)
        self.assertEqual(first, again)
        first_release, _ = self.app.dispatch('publish-plot-map', {'packet': original['packet'], 'expected_version': 0})
        self.assertEqual(first_release['record_count'], 2)
        with self.assertRaises(ServiceError):
            self.app.dispatch('publish-plot-map', {'packet': original['packet'], 'expected_version': 1})

    def test_source_corrected_and_restored_release_has_no_difference(self):
        play(self.app, load_steps('fixtures/demo.json'))
        restored, _ = self.app.dispatch('compare-publications', {'previous': 1, 'version': 3})
        corrected, _ = self.app.dispatch('compare-publications', {'previous': 1, 'version': 2})
        self.assertFalse(restored['difference'])
        self.assertTrue(corrected['difference'])

    def test_restriction_actions_are_registered(self):
        self.assertIn('plot-restriction-index', workflow.ACTIONS)
        self.assertIn('record-plot-briefing', workflow.ACTIONS)

    def test_geometry_cache_is_keyed_by_polygon_content(self):
        from service.domain import restriction
        from fractions import Fraction
        square = ((0, 0), (5, 0), (5, 5), (0, 5))
        first_area, first_total = restriction._cached_metric((square,), ())
        other = ((10, 10), (15, 10), (15, 15), (10, 15))
        other_area, _ = restriction._cached_metric((other,), ())
        again_area, again_total = restriction._cached_metric((square,), ())
        self.assertEqual((first_area, first_total), (Fraction(25), Fraction(25)))
        self.assertEqual(other_area, Fraction(25))
        self.assertIs(again_area, first_area)
        self.assertIs(again_total, first_total)
        self.assertLessEqual(restriction._cached_metric.cache_info().currsize, restriction.GEOMETRY_CACHE)
