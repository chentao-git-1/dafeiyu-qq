"""Use the owner's reviewed QQ paragraphs in AstrBot's native segmented sender."""
from copy import copy
from functools import wraps
import re

from astrbot.core.message.components import Plain, Record
from dafeiyu.dialogue.bubbles import OWNER_BUBBLES, paragraphs


FORMATTED = re.compile(r"(?m)^\s*(?:\|[^\n]*\||[-*+]\s+|\d+[.)、]\s+|#{1,6}\s+)")


def structured_text(text):
    return "```" in text or "~~~" in text or bool(FORMATTED.search(text))


def reviewed_text(parts, reviewed):
    """Recover original whitespace only if the visible fragments cover the same words in order."""
    if isinstance(reviewed, str) and reviewed:
        rest = reviewed
        for fragment in parts:
            rest = rest.lstrip()
            if not rest.startswith(fragment):
                break
            rest = rest[len(fragment):]
        else:
            if not rest.strip():
                return reviewed
    return " ".join(parts)


def apply_bubbles(result, reviewed, separate, prefix):
    if not result or not result.is_llm_result() or any(isinstance(part, Record) for part in result.chain):
        return
    indices = [i for i, part in enumerate(result.chain) if isinstance(part, Plain)]
    if not indices or indices[-1] - indices[0] + 1 != len(indices):
        return  # Keep images and other non-text components in their original positions.
    expected = prefix + reviewed
    first = indices[0]
    if len(indices) == 1:
        text = result.chain[first].text
    else:
        text = reviewed_text([result.chain[i].text.strip() for i in indices], expected)
    chunks = [text]
    if separate and text == expected and not structured_text(reviewed):
        chunks = paragraphs(reviewed)
        if chunks:
            chunks[0] = prefix + chunks[0]
    result.chain[first:indices[-1] + 1] = [Plain(part) for part in chunks]


def owner_bubble_decorator(process):
    async def decorate_owner(stage, event, reviewed, separate):
        # Stages are shared across chats. Keep this event's text whole through QQ
        # formatting and TTS, then hand its final components to the native sender.
        scoped = copy(stage)
        if scoped.content_cleanup_rule:
            scoped.split_mode = "regex"
            scoped.regex = r"\A.+\Z"  # still run the configured text filter
        else:
            scoped.enable_segmented_reply = False
        async for step in process(scoped, event):
            yield step
        prefix = stage.reply_prefix or ""
        within_limit = len(prefix) + len(reviewed) <= stage.words_count_threshold
        apply_bubbles(event.get_result(), reviewed, separate and within_limit, prefix)

    @wraps(process)
    def decorate(stage, event):
        separate = event.get_extra(OWNER_BUBBLES)
        result = event.get_result()
        reviewed = event.get_extra("dafeiyu_generation_final_text")
        if (type(separate) is not bool or not isinstance(reviewed, str) or not reviewed
                or not stage.enable_segmented_reply or not result
                or not result.is_llm_result() or not event.is_private_chat() or event.get_group_id()):
            return process(stage, event)
        return decorate_owner(stage, event, reviewed, separate)

    return decorate
