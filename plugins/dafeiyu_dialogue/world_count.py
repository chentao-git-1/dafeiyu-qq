"""Conservative text estimate for DeepSeek V4.1 Flash 1214 FishWorld packets.

The generated table contains public vocabulary only. Request strings are never
cached. Regenerate with scripts/build_world_vocab.py, including the MIT notice.
"""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re


_DIGEST = 'c82418fa452ad565274c1dc5ea560edcd5fe00d5e8b0b8cd8d8fa3be60ed1405'
_CJK = re.compile(r'[\u4e00-\u9fa5\u3040-\u30ff]+')
_DENSE_NUMBERS = re.compile(r'[0-9][0-9,./:;_|+\-]{11,}')
_NUMBER_PARTS = re.compile(r'[0-9]{1,3}|[^0-9]+')


@lru_cache(maxsize=1)
def vocabulary():
    try:
        data = Path(__file__).with_name('world_vocab.json').read_bytes().replace(b'\r\n', b'\n')
        if hashlib.sha256(data).hexdigest() != _DIGEST:
            return None
        table = json.loads(data)
        pairs = ''.join(table['pairs'])
        return (frozenset(''.join(table['singles'])),
                frozenset(pairs[i:i+2] for i in range(0, len(pairs), 2)),
                frozenset(''.join(table['triples'])))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def estimate(text, baseline):
    """Count verified adjacent pieces, leaving packet framing and media intact."""
    table = vocabulary()
    if not table or baseline > 2 * 131_072:
        return baseline
    singles, pairs, triples = table
    extra = saved = 0
    for block in _CJK.finditer(text):
        previous = ''
        skip = 0
        for ch in block[0]:
            if ch not in singles:
                extra += 1 + (ch in triples)
                previous = ''
                skip = 0
                continue
            if previous and previous + ch in pairs:
                # Three consecutive overlapping pairs can reduce to just one
                # merge. Do not grant all three or assume a particular order.
                if skip:
                    skip -= 1
                else:
                    saved += 1
                    skip = 2
            else:
                skip = 0
            previous = ch

    # Dense arrays contain separate digit groups and separators. The generic
    # one-token-per-three-ASCII approximation undercounts short numeric fields.
    for match in _DENSE_NUMBERS.finditer(text):
        value = match[0]
        extra += max(0, len(_NUMBER_PARTS.findall(value)) - (len(value) + 2) // 3)

    # Keep one third of the potential savings as slack for token boundaries
    # and mixed JSON. Never reduce the base estimate by more than a quarter.
    return baseline + extra - min(saved * 2 // 3, baseline // 4)
