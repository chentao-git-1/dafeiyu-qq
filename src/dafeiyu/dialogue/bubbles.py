"""Author-selected QQ text boundaries and their confirmed representation in a turn."""
import re


OWNER_BUBBLES = 'dafeiyu_owner_text_bubbles'
INTERRUPTIBLE_TAIL = 'dafeiyu_interruptible_text_tail'
BLANK_LINE = re.compile(r"\r?\n(?:[ \t]*\r?\n)+")


def paragraphs(text):
    return [part for part in BLANK_LINE.split(text) if part.strip()]


def reply_text(confirmed, event=None):
    texts = [row['text'] for row in confirmed if row.get('kind') == 'reply' and row.get('text')]
    if event is not None and event.get_extra(OWNER_BUBBLES) is True:
        body = event.get_extra('dafeiyu_generation_final_text')
        if texts and isinstance(body, str) and texts == [part.strip() for part in paragraphs(body)]:
            return body
        # Partial delivery can include deliberately identical bubbles. Keep only what QQ confirmed.
        return '\n'.join(texts)
    return '\n'.join(dict.fromkeys(texts))
