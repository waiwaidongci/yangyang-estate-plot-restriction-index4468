import unittest
from fractions import Fraction

from service.domain import restriction


def rect(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


class ExactAreaTests(unittest.TestCase):
    def test_adjacent_rectangles_union_without_double_counting(self):
        self.assertEqual(restriction.union_area([rect(0, 0, 2, 2), rect(2, 0, 4, 2)]), Fraction(8))

    def test_overlapping_rectangles_count_the_intersection_once(self):
        self.assertEqual(restriction.union_area([rect(0, 0, 2, 2), rect(1, 0, 3, 2)]), Fraction(6))

    def test_corridor_hole_is_subtracted(self):
        self.assertEqual(restriction.union_area([rect(0, 0, 4, 4)], [rect(1, 1, 3, 3)]), Fraction(12))

    def test_subtraction_larger_than_the_base_saturates_at_zero(self):
        self.assertEqual(restriction.union_area([rect(0, 0, 4, 4)], [rect(-1, -1, 5, 5)]), Fraction(0))

    def test_diagonal_polygons_keep_exact_area(self):
        triangle = [(0, 0), (6, 0), (0, 3)]
        self.assertEqual(restriction.union_area([triangle]), Fraction(9))
        halves = [[(0, 0), (4, 0), (0, 4)], [(4, 0), (4, 4), (0, 4)]]
        self.assertEqual(restriction.union_area(halves), Fraction(16))

    def test_ring_orientation_does_not_change_area(self):
        ring = rect(0, 0, 2, 2)
        self.assertEqual(restriction.union_area([ring]), restriction.union_area([list(reversed(ring))]))

    def test_empty_input_has_zero_area(self):
        self.assertEqual(restriction.union_area([]), Fraction(0))

    def test_band_boundaries_are_inclusive_at_30_and_60_percent(self):
        self.assertEqual(restriction.band_for(Fraction(299, 1000)), restriction.BAND_LOW)
        self.assertEqual(restriction.band_for(Fraction(30, 100)), restriction.BAND_MID)
        self.assertEqual(restriction.band_for(Fraction(60, 100)), restriction.BAND_MID)
        self.assertEqual(restriction.band_for(Fraction(601, 1000)), restriction.BAND_HIGH)

    def test_decimal_renders_fractions_deterministically(self):
        self.assertEqual(restriction.decimal(Fraction(1, 3)), '0.3333')
        self.assertEqual(restriction.decimal(Fraction(1, 20000)), '0.0001')
        self.assertEqual(restriction.decimal(Fraction(-7, 2)), '-3.5000')


class CorrectionChainTests(unittest.TestCase):
    def leaf(self, record, plot='alpha', polygon=None, mode='restricted', corrects=None):
        return {'record': record, 'payload': {
            'id': record, 'plot': plot, 'polygon': polygon or rect(0, 0, 10, 10),
            'mode': mode, 'order': 'o', 'corrects': corrects}}

    def test_adjacent_correction_collapses_to_one_effective_polygon(self):
        rows = [self.leaf('base'), self.leaf('fix', corrects='base')]
        plots, owners = restriction.split_rows(rows, set())
        self.assertEqual([item['id'] for item in plots['alpha']['restricted']], ['fix'])
        self.assertEqual(owners, {'fix': 'alpha'})

    def test_blocked_leaf_falls_back_to_its_predecessor(self):
        rows = [self.leaf('base'), self.leaf('fix', corrects='base')]
        plots, _ = restriction.split_rows(rows, {'fix'})
        self.assertEqual([item['id'] for item in plots['alpha']['restricted']], ['base'])

    def test_blocked_only_record_removes_the_plot_area(self):
        rows = [self.leaf('base')]
        plots, _ = restriction.split_rows(rows, {'base'})
        self.assertEqual(plots, {})

    def test_corridor_is_dropped_when_its_restriction_is_superseded(self):
        rows = [
            self.leaf('base'),
            self.leaf('fix', corrects='base'),
            self.leaf('lane', mode='corridor', polygon=rect(0, 0, 2, 2), corrects='base'),
        ]
        plots, _ = restriction.split_rows(rows, set())
        self.assertEqual(plots['alpha']['corridor'], [])

    def test_corridor_cuts_the_live_restriction(self):
        rows = [
            self.leaf('base'),
            self.leaf('lane', mode='corridor', polygon=rect(0, 0, 4, 10), corrects='base'),
        ]
        plots, _ = restriction.split_rows(rows, set())
        metric = restriction.plot_metric(plots['alpha'])
        self.assertEqual(metric['restricted_area'], Fraction(60))
        self.assertEqual(metric['total_area'], Fraction(100))


if __name__ == '__main__':
    unittest.main()
