"""Shared, event-local record of QQ deliveries confirmed by the sender."""
import asyncio
import time
import logging
from contextvars import ContextVar
from astrbot.api import logger
from dafeiyu.runtime.diagnostics import active
from dafeiyu.runtime.provenance import build
from dafeiyu.runtime.outbound import BOT, PREFIX, message_id
from dafeiyu.runtime.share_receipts import capture, rejected
from dafeiyu.dialogue.bubbles import reply_text as reply_text

WORLD_TURN = ContextVar('dafeiyu_delivering_world_turn', default=None)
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


def _confirm_world(store, key, peer, mid, first, sent_at):
    from dafeiyu.initiative import continuity
    # The dispatch ledger owns one ID per wake. Only the wire ledger can identify
    # a later bubble that belongs to another wake on the same account.
    root = continuity.root_for(store)
    conflict = root and continuity._read(root / 'plugin_data/dafeiyu_runtime/outgoing.db',
        'SELECT 1 FROM wire_share_receipts WHERE qq=? AND message_id=? AND tag<>?', (peer, mid, key))
    if not conflict:
        source = store.confirm_dispatch(key, mid, sent_at)
        # Reconciliation may already have confirmed this ID before send returned.
        if source or mid in store.world_reply_ids(key, {first, mid}):
            return source, mid
    if not first:
        store.unconfirmed_share(key)
    return None, None


async def send_world(event, source, send):
    key = 'world:' + str(event.get_extra('fishworld_wake_id'))
    store = event.get_extra('dafeiyu_contact_store')
    # A new wake owns a new choice even if another message used the same words.
    # Confirmed later bubbles in this same response share its existing receipt tag.
    if store and not event.get_extra('dafeiyu_owner_delivery_logged'):
        claimed = await asyncio.to_thread(store.track_world_send, key, source,
                                          event.get_extra('dafeiyu_contact_reservation') == key)
        if claimed is False:
            logger.info('[initiative-delivery] source=%s outcome=duplicate_wake', source)
            return False, None
    with capture(event.unified_msg_origin.removeprefix(PREFIX), key) as attempt:
        try:
            result = await send()
        except Exception as error:
            if not attempt.message_id:
                if store:
                    await asyncio.to_thread(store.unconfirmed_share, key, failed=rejected(error))
                logger.info('[initiative-delivery] source=%s outcome=%s', source, 'failed' if rejected(error) else 'waiting_receipt')
                raise
            result = None
    mid = attempt.message_id or message_id(result)
    if mid:
        confirmed = source
        if store:
            first = event.get_extra('dafeiyu_world_first_mid')
            confirmed, mid = await asyncio.to_thread(_confirm_world, store, key, attempt.peer,
                                                     str(mid), first, store.clock())
            if not mid:
                return result, None
            if not first:
                event.set_extra('dafeiyu_world_first_mid', mid)
        if confirmed and not event.get_extra('dafeiyu_owner_delivery_logged'):
            logger.info('[owner-delivery] source=%s %s', confirmed, build())
        event.set_extra('dafeiyu_owner_delivery_logged', True)
    else:
        if store:
            await asyncio.to_thread(store.unconfirmed_share, key, failed=rejected(result))
        logger.info('[initiative-delivery] source=%s outcome=%s', source, 'failed' if rejected(result) else 'waiting_receipt')
    return result, mid


def append_receipt(event, text, kind='reply', media_types=(), mid=None):
    confirmed = list(receipts(event))
    row={'kind': kind, 'text': text, 'at': time.time()}
    media=sorted({value for value in media_types if value in ('image','audio')})
    source = owner_delivery_source(event,media) if kind == 'reply' else None
    if source in ('world_share', 'world_progress') and not message_id({'message_id':mid}):
        return
    if mid:
        if any(r.get('message_id') == mid for r in confirmed):
            return
        row['message_id'] = mid
    if media:row['media_types']=media
    confirmed.append(row)
    event.set_extra(RECEIPTS_KEY, confirmed[-128:])
    if kind=='reply' and text and mid and (picture:=event.get_extra('dafeiyu_background_picture')):
        picture.text_receipt()
    if kind == 'reply' and (turn := active(event)) is not None:
        turn.phases.setdefault('first_reply', max(0, time.monotonic() - turn.started) * 1000)
    if source and text:
        try:
            from dafeiyu.initiative import continuity
            continuity.delivered(event,source,confirmed)
        except Exception as error:
            logging.getLogger(__name__).warning('Share context unavailable: %s',type(error).__name__)
    reservation = event.get_extra('dafeiyu_contact_reservation')
    if reservation and source not in ('world_share','world_progress') and kind=='reply' and (text or media):
        try:
            event.get_extra('dafeiyu_contact_store').finish_contact(reservation,True)
        except Exception as error:
            logging.getLogger(__name__).warning('Contact receipt unavailable: %s',type(error).__name__)
    if kind == "reply" and (text or media) and not event.get_extra("dafeiyu_owner_delivery_logged"):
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
