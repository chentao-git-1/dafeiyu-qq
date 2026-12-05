from pathlib import Path
import unittest
from dafeiyu.dialogue.persona import compact_persona, semantic_persona
from dafeiyu.life.topic_context import world_profile


class CharacterIdentity(unittest.TestCase):
    def test_everyday_card_keeps_fiction_behind_explicit_lookup(self):
        root=Path(__file__).resolve().parents[1]
        card=(root/'persona/live.md').read_text()
        for value in (card,compact_persona(card),semantic_persona(card)):
            self.assertIn('你叫陈听澜，自称听澜',value)
            for place in ('临湾','南桥区','海边小屋'):
                self.assertNotIn(place,value)
        self.assertIn('南桥区',world_profile()['place'])
        self.assertIn('听澜',world_profile()['summary'])

    def test_installed_display_names(self):
        root=Path(__file__).resolve().parents[1]
        for path in (root/'plugins').glob('*/metadata.yaml'):
            for line in path.read_text().splitlines():
                if line.startswith('display_name:'):
                    self.assertNotIn('鲸鲸',line,str(path))


if __name__=='__main__':
    unittest.main(argv=['test_character_identity'])
