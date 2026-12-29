"""QQ text boundaries shared by generation, delivery, interruption and receipts."""
import re
from itertools import pairwise


OWNER_BUBBLES = 'dafeiyu_owner_text_bubbles'
BUBBLE_PLAN = 'dafeiyu_owner_bubble_plan'
INTERRUPTIBLE_TAIL = 'dafeiyu_interruptible_text_tail'
PACEABLE_TAIL = 'dafeiyu_plain_text_bubbles'
BLANK_LINE = re.compile(r"\r?\n(?:[ \t]*\r?\n)+")
FORMATTED = re.compile(
    r"(?m)^(?:[ \t]*(?:\|[^\n]*\||[-*+][ \t]+|\d+[.)][ \t]+|\d+[、）]|"
    r"[一二三四五六七八九十]+、|#{1,6}[ \t]+|>)|(?: {4}|\t)\S)"
)
QUOTED = re.compile(r'“[^“”]*”|‘[^‘’]*’|「[^「」]*」|『[^『』]*』|"[^"]*"')
SENTENCE_BREAK = re.compile(r"(?<=[。！？!?～…])[ \t]*(?=\w)")
NEW_THOUGHT = re.compile(r"(?:对了|说起来|话说回来)[，,]|(?:那你|你|爸爸|要不要|能不能|要不)[^。！？!?]*[？?]")


def structured_text(text):
    return "```" in text or "~~~" in text or bool(FORMATTED.search(text))


def paragraphs(text):
    return [part for part in BLANK_LINE.split(text) if part.strip()]


def plan_bubbles(text, choice, *, casual, chat_lines=False, authored_lines=False):
    """Return only genuine send boundaries. A single reply needs no plan."""
    if choice is False or structured_text(text):
        return ()
    if "\n" in text:
        if not (casual or choice is True or authored_lines):
            return ()
        if "`" in text or any("\n" in quote[0] for quote in QUOTED.finditer(text)):
            return ()
        # A checked conversational reply can still explicitly choose its line breaks.
        # Detailed answers may use single newlines as soft wraps inside a paragraph.
        per_line = casual or authored_lines or (chat_lines and choice is True)
        lines = text.splitlines() if per_line else paragraphs(text)
        parts = tuple(line.strip() for line in lines if line.strip())
        return parts if len(parts) > 1 else ()
    if not casual or re.search(r'[`“”‘’「」『』"（）()]|://|www\.', text):
        return ()
    # Without an authored line break, keep related sentences together. A new
    # question or an aside can stand on its own. Explicit opt-in also permits
    # ordinary sentence boundaries. Keep punctuation with the original words.
    cuts = [match.end() for match in SENTENCE_BREAK.finditer(text)
            if choice is True or NEW_THOUGHT.match(text, match.end())]
    if not cuts:
        return ()
    return tuple(text[start:end].strip() for start, end in pairwise([0, *cuts, len(text)]))


def reviewed_parts(event, text):
    plan = event.get_extra(BUBBLE_PLAN)
    if plan is None:
        return paragraphs(text)  # In-flight replies from before a plugin reload.
    return list(plan[1]) if plan[0] == text else [text]


def reply_text(confirmed, event=None):
    texts = [row['text'] for row in confirmed if row.get('kind') == 'reply' and row.get('text')]
    if event is not None and event.get_extra(OWNER_BUBBLES) is True:
        body = event.get_extra('dafeiyu_generation_final_text')
        if texts and isinstance(body, str) and texts == [part.strip() for part in reviewed_parts(event, body)]:
            return body
        # Partial delivery can include deliberately identical bubbles. Keep only what QQ confirmed.
        return '\n'.join(texts)
    return '\n'.join(dict.fromkeys(texts))
