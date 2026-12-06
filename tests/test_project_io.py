from dataclasses import replace
import json
from unittest import TestCase
from engine import Project, architecture_checks, build_report, checklist, tep
from project_io import dump_project, load_project

class ProjectFileTests(TestCase):
    def test_roundtrip_and_legacy_report(self):
        project = replace(Project(), floors=5)
        loaded, done = load_project(dump_project(project, ["Озеленение"]))
        self.assertEqual(loaded, project)
        self.assertEqual(done, ["Озеленение"])
        checks, values = architecture_checks(project), tep(project)
        old = build_report(project, checks, values, checklist(project, checks, values))
        self.assertEqual(load_project(json.dumps(old, ensure_ascii=False).encode())[0], project)

    def test_malformed_or_wrong_types_rejected(self):
        invalid = [b'not json', b'[]', b'{"project":{}}', b'{"format":"archinorm-project","version":2,"project":{"site_area":NaN}}',
                   b'{"format":"archinorm-project","version":2,"project":{"name":5}}',
                   b'{"format":"archinorm-project","version":2,"project":{"apartments":100000000000000000000}}',
                   b'{"format":"archinorm-project","version":2,"project":{"complex_plan":"true"}}']
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ValueError): load_project(data)
