from pathlib import Path
import re
import unittest
from dafeiyu.dialogue.persona import compact_persona, semantic_persona
from dafeiyu.dialogue.tool_reference import TOOL_REFERENCE


class SlimCard(unittest.TestCase):
    def test_tools_are_on_demand_and_all_markers_survive(self):
        card=(Path(__file__).resolve().parents[1]/'persona/live.md').read_text()
        self.assertLessEqual(len(card.encode()),14909//2)
        self.assertEqual(re.findall(r'<!-- BEGIN_(\w+) -->',card),re.findall(r'<!-- END_(\w+) -->',card))
        self.assertEqual(card.count('<!-- BEGIN_'),9)
        for compiled in (card,compact_persona(card),semantic_persona(card)):
            self.assertIn('普通闲聊、接梗、表达情绪时不需要先调用工具',compiled)
            for parameter in ('target_qq','with_image=false','visibility=auto'):
                self.assertNotIn(parameter,compiled)
        self.assertIn('target_qq',TOOL_REFERENCE['提醒与回访'])
        self.assertIn('with_image=false',TOOL_REFERENCE['发布空间'])
        self.assertIn('visibility=auto',TOOL_REFERENCE['长期记忆'])
        self.assertIn('只有本人明确授权的公开内容可以跨会话使用',TOOL_REFERENCE['长期记忆'])


if __name__=='__main__':
    unittest.main(argv=['test_slim_card'])
