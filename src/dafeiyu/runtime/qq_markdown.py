"""Recognize NapCat private Markdown and its adjacent plain-text mirrors.

The caller verifies the sender, message ID and private scope. A mirror proves
only that two representations agree, never that a streamed message is final.
"""
from dataclasses import dataclass
import re

_MAX_CHARS = 65536
_MAX_PARTS = 512
_MARKDOWN = re.compile(r'\[CQ:markdown,(?:content|markdown)=([^\[\]]*)\]')
_EXTRA_PARAM = re.compile(r',\s*[\w.-]+\s*=')
_UNSAFE = re.compile(
    r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]'
    r'|(?:\[|&(?:amp;)*#91;)\s*CQ\s*:'
    r'|^[ \t]*>|!\[[^\[\]\n]*\]\(|<\s*(?:img|video|audio|blockquote|iframe|script)\b'
    r'|\{\s*"(?:type|content|markdown|message|data)"\s*:',
    re.I | re.M,
)


@dataclass(frozen=True, slots=True, repr=False)
class MarkdownText:
    """Decoded Markdown, plus the old adapter's full and first-only snapshots."""

    text: str
    first: str
    legacy: str
    confirmed: bool  # At least one matching Markdown/text pair.
    first_legacy: str
    paired: bool  # Every Markdown segment has its own matching mirror.


def _unescape(text):
    # One CQ decoding pass. An escaped ampersand must not introduce a new entity.
    return (text.replace('&#44;', ',').replace('&#91;', '[')
            .replace('&#93;', ']').replace('&amp;', '&'))


def _cq_parts(value):
    if len(value) > _MAX_CHARS:
        return None
    value = value.lstrip()
    parts = []
    pos = 0
    while pos < len(value):
        match = _MARKDOWN.match(value, pos)
        if not match or len(parts) >= _MAX_PARTS or _EXTRA_PARAM.search(match[1]):
            return None
        parts.append(('markdown', _unescape(match[1])))
        pos = value.find('[', match.end())
        if pos == -1:
            pos = len(value)
        plain = value[match.end():pos]
        if ']' in plain:
            return None
        if plain.strip():
            parts.append(('text', _unescape(plain)))
    return parts


def _array_parts(segments):
    if len(segments) > _MAX_PARTS:
        return None
    parts = []
    size = 0
    for segment in segments:
        if not isinstance(segment, dict) or segment.keys() != {'type', 'data'}:
            return None
        kind, data = segment['type'], segment['data']
        if kind not in ('markdown', 'text') or not isinstance(data, dict):
            return None
        key = 'text' if kind == 'text' else 'content' if 'content' in data else 'markdown'
        if data.keys() != {key} or not isinstance(data[key], str):
            return None
        size += len(data[key])
        if size > _MAX_CHARS:
            return None
        # JSON arrays already carry decoded text.
        parts.append((kind, data[key]))
    return parts


def extract_markdown(value) -> MarkdownText | None:
    """Accept only Markdown chunks, each optionally followed by its exact echo.

    Keep original line breaks, even when a plain copy omits surrounding spaces.
    Reject the whole chain on any other text, quote, media or ambiguous structure.
    """
    if isinstance(value, str):
        parts = _cq_parts(value)
    elif isinstance(value, list):
        parts = _array_parts(value)
    else:
        return None
    if not parts or len(parts) > _MAX_PARTS:
        return None
    chunks, legacy = [], []
    mirrors = i = 0
    while i < len(parts):
        kind, original = parts[i]
        if kind != 'markdown' or not original.strip():
            return None
        chunks.append(original)
        i += 1
        echo = ''
        if i < len(parts) and parts[i][0] == 'text':
            echo = parts[i][1].strip()
            if echo != original.strip():
                return None
            mirrors += 1
            i += 1
        # The old adapter stripped text groups but appended Markdown verbatim.
        legacy.append(original + echo)
    text = ''.join(chunks)
    if _UNSAFE.search(text):
        return None
    return MarkdownText(text=text, first=chunks[0], legacy=''.join(legacy).strip(),
                        confirmed=mirrors > 0, first_legacy=legacy[0].strip(),
                        paired=mirrors == len(chunks))


def normalize_segments(segments: list) -> list:
    """Return a fresh list for a private event without modifying the raw payload."""
    if not isinstance(segments, list):
        raise TypeError('Expected a OneBot message array')
    parsed = extract_markdown(segments)
    if not parsed or not parsed.confirmed:
        return list(segments)
    return [part for part in segments if part['type'] == 'markdown']
