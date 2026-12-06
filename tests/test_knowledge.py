import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from dataclasses import replace

from engine import Project, architecture_checks, load_knowledge, retrieve, validate
from knowledge import ensure_database, search_knowledge, knowledge_stats


class KnowledgeTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'catalog.sqlite3'

    def tearDown(self):
        self.tmp.cleanup()

    def test_real_versioned_catalog_is_indexed(self):
        stats = ensure_database(self.db)
        self.assertEqual(stats['documents'], 4)
        self.assertEqual(stats['total_cards'], 23)
        self.assertEqual(stats['rule_cards'], 5)
        self.assertEqual(stats['version'], '2.0.0')
        self.assertTrue(self.db.is_file())
        self.assertEqual(knowledge_stats(self.db), stats)

    def test_search_fts_and_filter_share_source_payloads(self):
        found = search_knowledge('эвакуация высота', verified_only=True, kind='rule', db_path=self.db)
        self.assertIn('residential_egress_height', [c['id'] for c in found])
        self.assertTrue(all(c['verified'] and c['kind'] == 'rule' for c in found))
        self.assertEqual(search_knowledge('абракадабра', db_path=self.db), [])
        self.assertEqual(search_knowledge('"() OR : *', db_path=self.db), [])
        self.assertEqual(search_knowledge(kind="'; DROP TABLE cards; --", db_path=self.db), [])
        self.assertEqual(knowledge_stats(self.db)['total_cards'], 23)
        self.assertTrue(all(c['document_id'] == 'almaty' for c in search_knowledge(document_id='almaty', db_path=self.db)))

    def test_read_only_path_uses_memory_without_losing_catalog(self):
        blocker = Path(self.tmp.name) / 'file'
        blocker.write_text('not a directory')
        stats = ensure_database(blocker / 'db.sqlite3')
        self.assertTrue(stats['available'])
        self.assertIn('в памяти', stats['storage'])
        self.assertEqual(stats['total_cards'], 23)

    def test_rebuild_uses_content_hash_not_just_same_version(self):
        source = Path(self.tmp.name) / 'source.json'
        data = {'version': 'test', 'documents': [], 'cards': [{'id':'a','title':'Первый','text':'Коридор','tags':'','kind':'educational','verified':False}]}
        source.write_text(json.dumps(data), encoding='utf8')
        self.assertEqual(ensure_database(self.db, source)['total_cards'], 1)
        data['cards'][0]['title'] = 'Обновлённый'
        source.write_text(json.dumps(data), encoding='utf8')
        self.assertEqual(search_knowledge('Обновлённый', db_path=self.db, source_path=source)[0]['id'], 'a')

    def test_reference_payload_has_auditable_provenance(self):
        for c in load_knowledge():
            with self.subTest(card=c['id']):
                if c['verified']:
                    self.assertTrue(c['url'].startswith('https://new-shop.ksm.kz/'))
                    self.assertTrue(c['clause'])
                    self.assertIsInstance(c['pdf_page'], int)
                    self.assertTrue(c['edition'])
                    self.assertTrue(c['verified_on'])


class ExpandedRuleTests(TestCase):
    def getcheck(self, id, **kwargs):
        p = replace(Project(), **kwargs)
        return next(c for c in architecture_checks(p) if c.id == id)

    def test_stairs_measurement_and_scope_boundaries(self):
        self.assertEqual(self.getcheck('stair').level, 'review')
        self.assertEqual(self.getcheck('stair', floors=1).level, 'review')
        self.assertEqual(self.getcheck('stair', floors=2, stair_width=1.05).level, 'pass')
        self.assertEqual(self.getcheck('stair', floors=2, stair_width=1.049).level, 'fail')
        self.assertEqual(self.getcheck('stair', corridor_type='Коридорный', stair_width=1.1).level, 'fail')
        self.assertEqual(self.getcheck('stair', floors=2, stair_width=1.05, building_height=76).level, 'review')

    def test_missing_dimensions_do_not_become_zero_or_pass(self):
        for id in ('evacuation_height', 'through_width', 'through_height'):
            self.assertEqual(self.getcheck(id).level, 'review')
        self.assertEqual(self.getcheck('evacuation_height', evacuation_height=2).level, 'pass')
        self.assertEqual(self.getcheck('evacuation_height', evacuation_height=1.99).level, 'fail')
        self.assertEqual(self.getcheck('through_width', through_passage_width=3.5).level, 'pass')
        self.assertEqual(self.getcheck('through_height', through_passage_height=4.25).level, 'pass')
        self.assertEqual(self.getcheck('through_height', through_passage_height=4.24).level, 'fail')

    def test_no_verified_sources_means_no_normative_pass_or_fail(self):
        p = replace(Project(), floors=5, evacuation_height=2, through_passage_width=3.5, through_passage_height=4.25)
        self.assertTrue(all(c.level == 'review' for c in architecture_checks(p, cards=[])))

    def test_new_optional_fields_are_validated(self):
        for data in ({'floors':True}, {'floors':1.5}, {'evacuation_height':float('nan')}, {'through_passage_width':0}, {'through_passage_height':float('inf')}, {'tutorial_criteria':'yes'}):
            with self.subTest(data=data):
                self.assertTrue(validate(replace(Project(), **data)))

    def test_project_goals_require_explicit_opt_in(self):
        self.assertFalse(any(c.educational for c in architecture_checks(Project())))
        goals = [c for c in architecture_checks(replace(Project(), tutorial_criteria=True)) if c.educational]
        self.assertEqual(len(goals), 3)
        self.assertTrue(all(c.source_id is None for c in goals))
