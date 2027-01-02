"""Rebuild the bundled text-counting data from the pinned official tokenizer.

Use --write to refresh the generated JSON. Without it, verify reproducibility.
Only this development script downloads data. No model code is imported.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.request import urlopen


REVISION = '1589ebaad349c28fa53ee02584ff0b48c1728522'
SOURCE = 'https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/resolve/' + REVISION + '/'
TOKENIZER = 'c90dfa01249db1be4245780a052ede752e1361c612ac6d08e2bdada7d599476b'
LICENSE = 'f2c6c602815669d292889e5be8c802f2ed950653b77999b1584e8e6aed25d040'
TARGET = Path(__file__).resolve().parents[1] / 'plugins' / 'dafeiyu_dialogue' / 'world_vocab.json'


def fetch(file, expected):
    with urlopen(SOURCE + file, timeout=45) as response:
        data = response.read(7_000_000)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f'Unexpected {file} digest')
    return data


def build():
    vocab = json.loads(fetch('tokenizer.json', TOKENIZER))['model']['vocab']
    # ByteLevel represents non-printable bytes as consecutive code points from 256.
    printable = [*range(33, 127), *range(161, 173), *range(174, 256)]
    alphabet = {b: chr(b) for b in printable}
    alphabet.update({b: chr(256 + i) for i, b in enumerate(b for b in range(256) if b not in printable)})
    reverse = {c: b for b, c in alphabet.items()}
    cjk = re.compile(r'[\u4e00-\u9fa5\u3040-\u30ff]{1,2}')
    words = set()
    for symbol in vocab:
        try:
            text = bytes(reverse[ch] for ch in symbol).decode('utf-8')
        except (KeyError, UnicodeDecodeError):
            # Special markers and partial byte pieces cannot be standalone words.
            continue
        if cjk.fullmatch(text):
            words.add(text)
    singles = {word for word in words if len(word) == 1}
    pairs = {word for word in words if len(word) == 2 and all(ch in singles for ch in word)}
    triples = set()
    for cp in [*range(0x3040, 0x3100), *range(0x4e00, 0x9fa6)]:
        ch = chr(cp)
        a, b, c = (alphabet[byte] for byte in ch.encode('utf-8'))
        if ch not in singles and a+b not in vocab and b+c not in vocab:
            triples.add(ch)
    if (len(singles), len(pairs), len(triples)) != (5393, 20502, 64):
        raise ValueError('Unexpected vocabulary shape')

    def chunks(values):
        s = ''.join(sorted(values))
        return [s[i:i+128] for i in range(0, len(s), 128)]

    table = dict(source=SOURCE + 'tokenizer.json', sha256=TOKENIZER,
                 license=fetch('LICENSE', LICENSE).decode('utf-8'),
                 singles=chunks(singles), pairs=chunks(pairs), triples=chunks(triples))
    return (json.dumps(table, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    args = parser.parse_args()
    payload = build()
    if args.write:
        TARGET.write_bytes(payload)
    elif TARGET.read_bytes().replace(b'\r\n', b'\n') != payload:
        raise SystemExit('Bundled counting data has changed')
    print(len(payload), hashlib.sha256(payload).hexdigest())
