"""Shared, event-local record of QQ deliveries confirmed by the sender."""
import time
import logging
from contextvars import ContextVar
from astrbot.api import logger
from dafeiyu.runtime.provenance import build
from dafeiyu.runtime.outbound import BOT, PREFIX
from dafeiyu.dialogue.bubbles import reply_text as reply_text

INTERIM_SEND = ContextVar('dafeiyu_interim_send', default=None)
RECEIPTS_KEY = 'dafeiyu_confirmed_delivery'


def receipts(event):
    return event.get_extra(RECEIPTS_KEY, []) or []


def owner_delivery_source(event, media=()):
    owner = "7000000001"
    if getattr(event,"unified_msg_origin",None) != PREFIX + owner or any(event.get_extra(k) for k in
            ("cron_job","cron_payload","fishworld_manual_test","fishworld_manual_wake","dafeiyu_semantic_forgetting")):
        return None
    message = getattr(event,"message_obj",None)
    raw = getattr(message,"raw_message",None)
    if (not callable(getattr(raw,"get",None)) or raw.get("post_type")!="message"
            or str(raw.get("self_id"))!=BOT or str(raw.get("user_id"))!=owner):
        return None
    if event.get_extra("fishworld_wake_id") and str(message.message_id).startswith("fishworld_"):
        flow = event.get_extra("dafeiyu_world_activity") or {}
        if (event.get_extra("fishworld_confirmed_progress") or flow.get("image_done")
                or "image" in media and flow.get("resume")):
            return "world_progress"
        return "world_share"
    if event.get_extra("dafeiyu_generation_contract"):
        return "owner_reply"


def append_receipt(event, text, kind='reply',media_types=()):
    confirmed = list(receipts(event))
    row={'kind': kind, 'text': text, 'at': time.time()}
    media=sorted({value for value in media_types if value in ('image','audio')})
    if media:row['media_types']=media
    confirmed.append(row)
    event.set_extra(RECEIPTS_KEY, confirmed[-128:])
    reservation = event.get_extra('dafeiyu_contact_reservation')
    if reservation and kind=='reply' and (text or media):
        try:
            event.get_extra('dafeiyu_contact_store').finish_contact(reservation,True)
        except Exception as error:
            logging.getLogger(__name__).warning('Contact receipt unavailable: %s',type(error).__name__)
    if kind == "reply" and (text or media) and not event.get_extra("dafeiyu_owner_delivery_logged"):
        source = owner_delivery_source(event,media)
        if source:
            event.set_extra("dafeiyu_owner_delivery_logged",True)
            logger.info("[owner-delivery] source=%s %s",source,build())
    if kind == 'reply' and event.get_extra('dafeiyu_activity_input', None):
        try:
            from data.plugins.dafeiyu_social.access import record_delivery
            record_delivery(event)
        except ImportError:
            pass
        except Exception as error:
            # QQ delivery already succeeded. Metadata failure must not resend it.
            logging.getLogger(__name__).warning('Dialogue metadata not saved: %s', type(error).__name__)
