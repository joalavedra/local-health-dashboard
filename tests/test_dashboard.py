import json
from pathlib import Path
import unittest

from compute_metrics import DERIVED_MEASUREMENTS


def all_panels(panels):
    for panel in panels:
        yield panel
        yield from all_panels(panel.get('panels', []))


class DashboardContractTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / 'provisioning/dashboards/health-stats.json'
        self.dashboard = json.loads(path.read_text())
        self.panels = list(all_panels(self.dashboard['panels']))

    def test_every_query_filters_the_selected_device_and_current_model(self):
        for panel in self.panels:
            for target in panel.get('targets', []):
                with self.subTest(panel=panel['title'], ref=target['refId']):
                    if target.get('rawQuery'):
                        self.assertIn('"Device" =~ /^$Device$/', target['query'])
                        if any(f'FROM "{m}"' in target['query'] for m in DERIVED_MEASUREMENTS):
                            self.assertIn('"model" = \'2\'', target['query'])
                    else:
                        self.assertTrue(any(t['key'] == 'Device' for t in target['tags']))
                        if target.get('measurement') in DERIVED_MEASUREMENTS:
                            self.assertTrue(any(t['key'] == 'model' and t['value'] == '2' for t in target['tags']))

    def test_daily_cards_use_explicit_missing_values(self):
        for panel in self.panels:
            if panel['id'] in [201, 203, 50, 211, 30]:
                self.assertIn('"DailyStatus"', panel['targets'][0]['query'])
                self.assertTrue(panel['fieldConfig']['defaults']['mappings'])
                self.assertEqual(panel['timeFrom'], '36h')

    def test_insight_text_uses_a_table_result(self):
        panel = next(p for p in self.panels if p['id'] == 223)
        self.assertEqual(panel['targets'][0]['resultFormat'], 'table')
        self.assertEqual(panel['options']['reduceOptions']['fields'], '/^last$/')

    def test_unready_vital_watch_has_a_distinct_label(self):
        panel = next(p for p in self.panels if p['id'] == 206)
        mapping = panel['fieldConfig']['defaults']['mappings'][0]['options']
        self.assertIn('-1', mapping)
        self.assertNotEqual(mapping['-1']['text'], mapping['0']['text'])

    def test_panel_ids_are_unique_and_top_level_panels_do_not_overlap(self):
        ids = [p['id'] for p in self.panels]
        self.assertEqual(len(ids), len(set(ids)))
        occupied = set()
        for panel in self.dashboard['panels']:
            grid = panel['gridPos']
            for x in range(grid['x'], grid['x'] + grid['w']):
                for y in range(grid['y'], grid['y'] + grid['h']):
                    self.assertNotIn((x, y), occupied, panel['title'])
                    occupied.add((x, y))

    def test_default_view_stays_focused_and_details_are_collapsed(self):
        visible = [p for p in self.dashboard['panels'] if p['type'] != 'row']
        self.assertLessEqual(len(visible), 10)
        self.assertTrue({251, 252, 253, 255, 256}.issubset({p['id'] for p in visible}))
        self.assertTrue(all(p['collapsed'] for p in self.dashboard['panels']
                            if p['type']=='row' and p['panels']))
