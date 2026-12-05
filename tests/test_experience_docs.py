import json
from pathlib import Path
import re
import unittest

ROOT=Path(__file__).resolve().parents[1]


class Docs(unittest.TestCase):
    def test_quick_reference_matches_installed_schema_defaults(self):
        readme=(ROOT/'README.md').read_text()
        rows=re.findall(r'^\| (\w+_\w+) \| [^|]+ \| (\S+) \| (\S+) \|',readme,re.M)
        self.assertEqual(len(rows),8)
        for key,default,recommended in rows:
            flags=[json.loads(p.read_text())[key] for p in (ROOT/'plugins').glob('*/_conf_schema.json')
                   if key in json.loads(p.read_text())]
            self.assertEqual(len(flags),1,key)
            self.assertEqual(str(flags[0]['default']).lower(),default,key)
            if 'options' in flags[0]:self.assertIn(recommended,flags[0]['options'])

    def test_changelog_dates_and_link_destinations(self):
        log=ROOT/'docs/CHANGELOG.md'
        text=log.read_text()
        dates=re.findall(r'^(?:此前 )?(\d{4}-\d{2}-\d{2})',text,re.M)
        self.assertEqual(dates,sorted(dates,reverse=True))
        self.assertEqual(len(dates),23)
        for link in re.findall(r'\]\(([^)]+)\)',text):
            self.assertTrue((log.parent/link).exists(),link)


if __name__=='__main__':
    unittest.main(argv=['test_experience_docs'])
