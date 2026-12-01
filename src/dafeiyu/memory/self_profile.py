"""Identity and optional initial interests, separate from people's private preferences."""
from functools import lru_cache
import json
from pathlib import Path

IDENTITY_FIELDS = ('version', 'name', 'self_name', 'tone', 'judgement')

@lru_cache(maxsize=1)
def self_profile():
    value=json.loads(Path(__file__).with_name('self_profile.json').read_text(encoding='utf-8'))
    if 'self_name' not in value:
        # An existing installation may retain its own copy of the previous schema.
        if value['name'] == '哦鲸鲸':
            value['name'] = '陈听澜'
        value['self_name'] = '听澜' if value['name'] == '陈听澜' else value['name']
    assert set(value)=={'version','name','self_name','tone','likes','judgement','interest_mode'}
    assert isinstance(value['likes'],list) and all(isinstance(x,str) and len(x)<60 for x in value['likes'])
    assert value['interest_mode']=='initial_optional'
    return value


def identity_profile():
    value=self_profile()
    return {key:value[key] for key in IDENTITY_FIELDS}

def profile_context():
    value=self_profile()
    return (f"\n【{value['self_name']}自己的画像】\n你叫{value['name']}，自称{value['self_name']}。"
        +value['tone']+'。'+value['judgement']+'。'
        '初始兴趣可按需要查询，过去喜欢什么不规定此刻要聊什么；这些不是人的资料或现实身体生活记录。')
