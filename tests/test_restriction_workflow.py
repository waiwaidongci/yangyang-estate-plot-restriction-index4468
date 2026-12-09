import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError


def rect(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


def survey(record, plot, polygon, mode='restricted', corrects=None):
    entry = {'id': record, 'plot': plot, 'polygon': polygon, 'mode': mode, 'order': 'work order'}
    if corrects is not None:
        entry['corrects'] = corrects
    return entry


class RestrictionIndexWorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Application(Path(directory.name) / 'restriction.sqlite3',
                               workflow.configure, workflow.ACTIONS)

    def dispatch(self, action, data):
        return self.app.dispatch(action, data)[0]

    def stage_and_publish(self, packet, expected):
        self.dispatch('stage-plot-survey', packet)
        return self.dispatch('publish-plot-map',
                             {'packet': packet['packet'], 'expected_version': expected})

    def test_index_reports_area_ratio_band_and_delta_after_publication(self):
        packet = {'packet': 'base', 'source': 'survey', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10)),
            survey('base-c', 'alpha', rect(0, 0, 3, 10), mode='corridor', corrects='base-r')]}
        self.stage_and_publish(packet, 0)
        plot = self.dispatch('plot-restriction-index', {'plot': 'alpha'})['plots'][0]
        self.assertEqual(plot['restricted_area_sqm'], '70.0000')
        self.assertEqual(plot['total_area_sqm'], '100.0000')
        self.assertEqual(plot['restricted_ratio'], '0.7000')
        self.assertEqual(plot['band'], 'above_60')
        self.assertEqual(plot['delta_sqm'], '70.0000')
        self.assertTrue(plot['changed'])
        self.assertIsNone(plot['briefing'])

    def test_adjacent_correction_counts_once_and_keeps_change_marker_at_zero_delta(self):
        self.stage_and_publish({'packet': 'v1', 'source': 's', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10))]}, 0)
        self.stage_and_publish({'packet': 'v2', 'source': 's', 'entries': [
            survey('fix-r', 'alpha', rect(0, 0, 10, 10), corrects='base-r')]}, 1)
        plot = self.dispatch('plot-restriction-index', {'plot': 'alpha'})['plots'][0]
        self.assertEqual(plot['restricted_area_sqm'], '100.0000')
        self.assertEqual(plot['delta_sqm'], '0.0000')
        self.assertTrue(plot['changed'])

    def test_site_index_aggregates_all_plots_by_area_not_average_ratio(self):
        entries = []
        for name, corridor_width in (('alpha', 8), ('bravo', 7), ('charlie', 3)):
            entries.append(survey(f'{name}-r', name, rect(0, 0, 10, 10)))
            entries.append(survey(f'{name}-c', name, rect(0, 0, corridor_width, 10),
                                  mode='corridor', corrects=f'{name}-r'))
        self.stage_and_publish({'packet': 'all', 'source': 's', 'entries': entries}, 0)
        result = self.dispatch('plot-restriction-index', {})
        self.assertEqual(result['site']['restricted_area_sqm'], '120.0000')
        self.assertEqual(result['site']['total_area_sqm'], '300.0000')
        self.assertEqual(result['site']['restricted_ratio'], '0.4000')
        self.assertEqual(result['site']['band'], 'between_30_and_60')
        bands = {row['plot']: row['band'] for row in result['plots']}
        self.assertEqual(bands, {'alpha': 'below_30', 'bravo': 'between_30_and_60',
                                 'charlie': 'above_60'})

    def test_pagination_follows_plot_cursor(self):
        entries = [survey(f'plot-{index}-r', f'plot-{index}', rect(0, 0, 1, 1)) for index in range(5)]
        self.stage_and_publish({'packet': 'many', 'source': 's', 'entries': entries}, 0)
        first = self.dispatch('plot-restriction-index', {'limit': 2})
        self.assertEqual([row['plot'] for row in first['plots']], ['plot-0', 'plot-1'])
        self.assertEqual(first['next_after'], 'plot-1')
        second = self.dispatch('plot-restriction-index', {'limit': 2, 'after': first['next_after']})
        self.assertEqual([row['plot'] for row in second['plots']], ['plot-2', 'plot-3'])
        self.assertEqual(second['next_after'], 'plot-3')
        last = self.dispatch('plot-restriction-index', {'limit': 2, 'after': second['next_after']})
        self.assertEqual([row['plot'] for row in last['plots']], ['plot-4'])
        self.assertIsNone(last['next_after'])

    def test_sub_square_metre_area_is_still_displayed(self):
        self.stage_and_publish({'packet': 'tiny', 'source': 's', 'entries': [
            survey('tiny-r', 'mini', [(0, 0), (1, 0), (0, 1)])]}, 0)
        plot = self.dispatch('plot-restriction-index', {'plot': 'mini'})['plots'][0]
        self.assertEqual(plot['restricted_area_sqm'], '0.5000')
        self.assertTrue(plot['sub_square_metre'])

    def test_unknown_plot_returns_a_404(self):
        self.stage_and_publish({'packet': 'base', 'source': 's', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10))]}, 0)
        with self.assertRaises(ServiceError) as caught:
            self.dispatch('plot-restriction-index', {'plot': 'ghost'})
        self.assertEqual(caught.exception.code, 'plot_unknown')

    def test_same_version_rerun_is_byte_identical(self):
        self.stage_and_publish({'packet': 'base', 'source': 's', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10)),
            survey('base-c', 'alpha', rect(0, 0, 3, 10), mode='corridor', corrects='base-r')]}, 0)
        first = json.dumps(self.dispatch('plot-restriction-index', {}), sort_keys=True)
        second = json.dumps(self.dispatch('plot-restriction-index', {}), sort_keys=True)
        self.assertEqual(first, second)

    def test_restore_returns_the_restored_version_results(self):
        self.stage_and_publish({'packet': 'v1', 'source': 's', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10))]}, 0)
        original = self.dispatch('plot-restriction-index', {'version': 1, 'plot': 'alpha'})
        self.stage_and_publish({'packet': 'v2', 'source': 's', 'entries': [
            survey('fix-r', 'alpha', rect(0, 0, 5, 5), corrects='base-r')]}, 1)
        self.dispatch('restore-plot-map', {'version': 1, 'expected_version': 2, 'reason': 'rollback'})
        restored = self.dispatch('plot-restriction-index', {'version': 3, 'plot': 'alpha'})
        self.assertEqual(restored['plots'][0]['restricted_area_sqm'],
                         original['plots'][0]['restricted_area_sqm'])
        self.assertEqual(restored['plots'][0]['delta_sqm'], original['plots'][0]['delta_sqm'])

    def test_historical_read_ignores_live_withdrawal_overlay(self):
        self.stage_and_publish({'packet': 'v1', 'source': 's', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10))]}, 0)
        self.dispatch('flag-evidence', {'incident': 'hold', 'record': 'base-r', 'effect': 'block',
                                        'cause': 'late notice', 'expected_incident_sequence': 0})
        historical = self.dispatch('plot-restriction-index', {'version': 1, 'plot': 'alpha'})
        self.assertEqual(historical['plots'][0]['restricted_area_sqm'], '100.0000')
        self.assertIsNone(historical['plots'][0]['briefing'])

    def test_late_withdrawal_keeps_briefing_value_and_marks_rebrief_required(self):
        self.stage_and_publish({'packet': 'v1', 'source': 's', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10))]}, 0)
        self.stage_and_publish({'packet': 'v2', 'source': 's', 'entries': [
            survey('fix-r', 'alpha', rect(0, 0, 10, 10), corrects='base-r')]}, 1)
        briefing = self.dispatch('record-plot-briefing', {'plot': 'alpha', 'note': 'desk sheet'})
        self.assertEqual(briefing['briefed_restricted_area_sqm'], '100.0000')
        self.dispatch('flag-evidence', {'incident': 'late-hold', 'record': 'fix-r', 'effect': 'block',
                                        'cause': 'withdrawal arrived after briefing',
                                        'expected_incident_sequence': 0})
        plot = self.dispatch('plot-restriction-index', {'plot': 'alpha'})['plots'][0]
        self.assertTrue(plot['briefing']['rebrief_required'])
        self.assertEqual(plot['briefing']['disposition'], 'hold_briefed_value_pending_rebrief')
        self.assertEqual(plot['briefing']['late_withdrawn_records'], ['fix-r'])
        # The briefed (old) area is retained and the plot is not released on it.
        self.assertEqual(plot['briefing']['briefed_restricted_area_sqm'], '100.0000')

    def test_rebriefing_clears_the_stale_marker(self):
        self.stage_and_publish({'packet': 'v1', 'source': 's', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10))]}, 0)
        self.dispatch('record-plot-briefing', {'plot': 'alpha'})
        self.dispatch('flag-evidence', {'incident': 'hold', 'record': 'base-r', 'effect': 'block',
                                        'cause': 'notice', 'expected_incident_sequence': 0})
        stale = self.dispatch('plot-restriction-index', {'plot': 'alpha'})['plots'][0]
        self.assertTrue(stale['briefing']['rebrief_required'])
        self.dispatch('clear-evidence', {'incident': 'hold', 'cause': 'resolved',
                                         'expected_incident_sequence': 1})
        fresh = self.dispatch('record-plot-briefing', {'plot': 'alpha', 'note': 're-briefed'})
        self.assertFalse(fresh['rebrief_required'])
        current = self.dispatch('plot-restriction-index', {'plot': 'alpha'})['plots'][0]
        self.assertFalse(current['briefing']['rebrief_required'])
        self.assertEqual(current['briefing']['note'], 're-briefed')

    def test_briefing_requires_a_published_plot(self):
        with self.assertRaises(ServiceError) as caught:
            self.dispatch('record-plot-briefing', {'plot': 'ghost'})
        self.assertEqual(caught.exception.code, 'plot_unknown')

    def test_briefing_cannot_target_a_historical_version(self):
        self.stage_and_publish({'packet': 'v1', 'source': 's', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10))]}, 0)
        self.stage_and_publish({'packet': 'v2', 'source': 's', 'entries': [
            survey('fix-r', 'alpha', rect(0, 0, 5, 5), corrects='base-r')]}, 1)
        with self.assertRaises(ServiceError) as caught:
            self.dispatch('record-plot-briefing', {'plot': 'alpha', 'version': 1})
        self.assertEqual(caught.exception.code, 'version_not_live')

    def test_empty_database_reads_back_an_empty_index(self):
        result = self.dispatch('plot-restriction-index', {})
        self.assertEqual(result['version'], 0)
        self.assertEqual(result['plots'], [])
        self.assertEqual(result['site']['restricted_area_sqm'], '0.0000')
        self.assertEqual(result['site']['band'], 'below_30')

    def test_warn_withdrawal_keeps_the_area_while_block_removes_the_leaf(self):
        self.stage_and_publish({'packet': 'v1', 'source': 's', 'entries': [
            survey('base-r', 'alpha', rect(0, 0, 10, 10))]}, 0)
        self.dispatch('flag-evidence', {'incident': 'soft', 'record': 'base-r', 'effect': 'warn',
                                        'cause': 'notice', 'expected_incident_sequence': 0})
        warned = self.dispatch('plot-restriction-index', {'plot': 'alpha'})['plots'][0]
        self.assertEqual(warned['restricted_area_sqm'], '100.0000')
        self.dispatch('flag-evidence', {'incident': 'hard', 'record': 'base-r', 'effect': 'block',
                                        'cause': 'notice', 'expected_incident_sequence': 1})
        blocked = self.dispatch('plot-restriction-index', {'plot': 'alpha'})['plots'][0]
        self.assertEqual(blocked['restricted_area_sqm'], '0.0000')
        self.assertEqual(blocked['total_area_sqm'], '0.0000')
        self.assertEqual(blocked['band'], 'below_30')


if __name__ == '__main__':
    unittest.main()
