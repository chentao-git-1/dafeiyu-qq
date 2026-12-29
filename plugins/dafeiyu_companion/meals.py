"""Isolated, owner-private proposals. Only a fresh QQ approval can call submit."""
import asyncio
import contextvars
import datetime as dt
import json
import logging
import re
import secrets
import time

from dafeiyu.initiative import meal_intent as intent
from dafeiyu.memory.owner_days import OWNER, ORIGIN
from dafeiyu.runtime.outbound import BOT, message_id
from dafeiyu.runtime.share_receipts import capture

from . import meal_gateway as gateway, meal_setup, pocket
from .meal_store import Store

LOG = logging.getLogger(__name__)
TZ = dt.timezone(dt.timedelta(hours=8))
STATUS = re.compile(r'外卖状态(?:\s*([a-fA-F0-9]{8}))?')
UNKNOWN = '提交结果待核实。请先到官方应用查看订单，系统不会重复提交。'
STATES = {'preparing': '正在查询', 'offering': '正在发报价', 'offered': '待你确认，尚未下单',
          'checking': '正在复核报价', 'submitting': '提交中，请勿重复确认', 'unknown': UNKNOWN,
          'changed': '报价变化，原确认失效', 'stopped': '已停止，未提交', 'expired': '已过期，未提交',
          'unsent': '报价发送未确认，不能提交', 'cancelled': '已放弃，未提交'}


def command(event):
    """Never use an LLM decision, forwarded component, quote or synthetic turn as approval."""
    text = (event.message_str or '').strip()
    match = intent.CONTROL.fullmatch(text)
    status = STATUS.fullmatch(text)
    wallet = {'零花钱':'wallet', '听澜钱包':'wallet', '零花钱明细':'statement'}.get(text)
    if not (match or status or wallet or text == '外卖配置'):
        return None
    if (not event.is_private_chat() or event.get_platform_name() != 'aiocqhttp'
            or event.get_platform_id() != 'dafeiyu-qq' or event.unified_msg_origin != ORIGIN
            or str(event.get_sender_id()) != OWNER
            or any(event.get_extra(k) for k in intent.BLOCK + ('fishworld_wake_id',))):
        return None
    raw = event.message_obj.raw_message
    if (not callable(getattr(raw, 'get', None)) or raw.get('post_type') != 'message'
            or raw.get('message_type') != 'private' or raw.get('group_id')
            or raw.get('sub_type') not in ('friend', None)
            or str(raw.get('self_id')) != BOT or str(raw.get('user_id')) != OWNER
            or str((raw.get('sender') or {}).get('user_id')) != OWNER):
        return None
    mid, sent, body = str(raw.get('message_id')), raw.get('time'), raw.get('message')
    if (mid != str(event.message_obj.message_id) or not re.fullmatch(r'-?[1-9][0-9]{0,23}', mid)
            or type(sent) is not int or not -5 <= time.time() - sent <= 90):
        return None
    if isinstance(body, list):
        if len(body) != 1 or not callable(getattr(body[0], 'get', None)) or body[0].get('type') != 'text':
            return None
        body = (body[0].get('data') or {}).get('text')
    if not isinstance(body, str) or body.strip() != text or str(raw.get('raw_message', '')).strip() != text:
        return None
    if match:
        return ('confirm' if match[1] == '确认外卖' else 'cancel', match[2].upper(), mid, sent)
    if wallet:
        return (wallet, None, mid, sent)
    return ('status' if status else 'settings', status[1].upper() if status and status[1] else None, mid, sent)


def yuan(cents):
    return f'{cents // 100}.{cents % 100:02d} 元'


def card(code, brand, summary, expires):
    until = dt.datetime.fromtimestamp(expires, TZ).strftime('%H:%M:%S')
    parts = ['【点餐确认 · 尚未下单】', gateway.NAMES[brand] + ' · ' + summary['mode'],
             summary['store'], *(f'{s} × {n}' for s, n, _ in summary['lines'])]
    if summary['coupons']:
        parts.append(f"使用平台匹配的 {summary['coupons']} 张优惠券")
    total = '合计 ' + yuan(summary['total'])
    if summary['fee'] is not None:
        total += '（含配送费 ' + yuan(summary['fee'])
        if summary.get('packing'):
            total += '、打包费 ' + yuan(summary['packing'])
        total += '）'
    funding = ('听澜请客 · 你付款后按核实金额记入她的零花钱支出'
               if summary.get('treat') else '普通代点 · 不动听澜的零花钱')
    parts.extend((total, funding, '商家备注「' + (summary['remark'] or '无') + '」',
                  f'北京时间 {until} 前单独发下方指令。确认后你自己付款。',
                  '确认外卖 ' + code, '放弃外卖 ' + code))
    return '\n'.join(parts)


def update(brand, state, warning=''):
    prefix = '【' + gateway.NAMES[brand] + '订单】'
    if warning:
        return prefix + state + '。' + warning
    if state in ('待付款', '待支付', '等待支付', '未支付', '待核实'):
        return prefix + ('已创建，状态待核实' if state == '待核实' else state) + '。请在官方应用的订单里核对金额并自行付款。'
    if brand == 'luckin' and state == '等待取餐':
        return prefix + '可以到店自提了，取餐码请看瑞幸应用。'
    return prefix + state + '。'


class Meals:
    def __init__(self, context, root):
        self.context, self.root = context, root
        self.store = Store(root)
        self.available = ()
        self.wallet = None
        self.running = False
        self.tasks = set()

    def spawn(self, coro):
        # No agent, world wake, QQ receipt or reply context is inherited.
        task = asyncio.create_task(coro, context=contextvars.Context())
        self.tasks.add(task)
        task.add_done_callback(self._finish)

    def _finish(self, task):
        self.tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            LOG.warning('Meal background job stopped (%s)', type(error).__name__)

    async def start(self):
        try:
            await asyncio.to_thread(self.store.boot)
            self.available = await asyncio.to_thread(meal_setup.enabled, self.root)
            await self.refresh_wallet()
            self.running = True
            self.spawn(self.watch())
        except Exception as exc:
            LOG.warning('Meal module unavailable (%s)', type(exc).__name__)

    async def close(self):
        self.running = False
        self.available = ()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def refresh_wallet(self):
        try:
            self.wallet = await asyncio.to_thread(self.store.wallet)
        except Exception as error:
            self.wallet = None
            LOG.warning('Allowance unavailable (%s)', type(error).__name__)

    async def notify(self, body):
        from astrbot.api.event import MessageChain
        from astrbot.core.message.components import Plain
        try:
            with capture(OWNER, 'meal:' + secrets.token_hex(8)) as attempt:
                result = await asyncio.wait_for(self.context.send_message(
                    ORIGIN, MessageChain(chain=[Plain(body)])), timeout=25)
                return attempt.message_id or message_id(result)
        except Exception as e:
            LOG.warning('Meal notification unconfirmed (%s)', type(e).__name__)
            return None

    def enqueue(self, source, plan):
        if self.running and plan and plan['brand'] in self.available:
            self.spawn(self.propose(source, plan))

    async def present(self, code, brand, summary):
        try:
            expires = await asyncio.to_thread(self.store.prepare, code, summary)
        except pocket.WalletError as exc:
            await asyncio.to_thread(self.store.transition, code, 'preparing', 'stopped')
            await self.notify('【未下单】' + str(exc))
            return
        if expires:
            mid = await self.notify(card(code, brand, summary, expires))
            await asyncio.to_thread(self.store.delivered, code, mid)

    async def propose(self, source, plan):
        brand = plan['brand']
        code = await asyncio.to_thread(self.store.reserve, source, plan)
        if not code:
            return
        try:
            cfg = await asyncio.to_thread(meal_setup.read, self.root, brand)
            if not cfg:
                raise gateway.Problem('请先在电脑上授权。')
            async with asyncio.timeout(65):
                async with gateway.connect(cfg) as api:
                    summary, _ = await gateway.quote(api, cfg, plan)
            if cfg != await asyncio.to_thread(meal_setup.read, self.root, brand):
                raise gateway.Problem(gateway.CHANGED)
            await self.present(code, brand, summary)
        except Exception as exc:
            if await asyncio.to_thread(self.store.transition, code, 'preparing', 'stopped'):
                reason = gateway.explanation(exc) or '暂时没拿到可靠报价。'
                await self.notify('【' + gateway.NAMES[brand] + ' · 未下单】' + reason)

    async def handle(self, action, code, mid, sent):
        if not self.running:
            await self.notify('点餐模块未启动。')
            return
        if action in ('wallet','statement'):
            await self.refresh_wallet()
            details = action == 'statement'
            view = await asyncio.to_thread(self.store.wallet, details=True) if details else self.wallet
            await self.notify(pocket.report(view, details))
            return
        if action == 'settings':
            self.available = await asyncio.to_thread(meal_setup.enabled, self.root)
            names = '、'.join(intent.LABELS[b] for b in self.available) or '尚未在电脑上授权'
            await self.notify('点餐配置 · ' + names + '。账号授权只在电脑上设置，请勿把令牌发到聊天。')
            return
        if action == 'status':
            row = await asyncio.to_thread(self.store.latest, code)
            if not row:
                await self.notify('没有找到对应的点餐记录。')
            elif row['state'] == 'offered':
                await self.notify(card(row['code'], row['brand'], json.loads(row['summary']), row['expires']))
            elif row['state'] == 'submitted':
                await self.follow(row, requested=True)
            else:
                await self.notify(gateway.NAMES[row['brand']] + ' · ' + STATES[row['state']])
            return
        if action not in ('confirm', 'cancel'):
            return
        order = await asyncio.to_thread(self.store.decide, code, mid, sent, action == 'confirm')
        if not order:
            await self.notify('这条指令没有匹配到有效的待确认报价。可以发“外卖状态”查看进度。')
        elif action == 'cancel':
            await self.notify('已放弃这份报价，未下单。')
        else:
            await self.purchase(order, mid)

    async def purchase(self, order, mid):
        code, brand = order['code'], order['brand']
        previous = json.loads(order['summary'])
        plan = json.loads(order['plan'])
        stored = False
        async def claim():
            try:
                ok = self.running and await asyncio.to_thread(self.store.authorize, code, mid, previous['binding'])
            except pocket.WalletError as exc:
                raise gateway.Problem(str(exc)) from None
            if ok and previous.get('treat'):
                await self.refresh_wallet()
            return ok
        try:
            cfg = await asyncio.to_thread(meal_setup.read, self.root, brand)
            if not cfg or gateway.fingerprint(cfg) != previous['binding']:
                raise gateway.Problem(gateway.CHANGED)
            async with asyncio.timeout(75):
                async with gateway.connect(cfg) as api:
                    current, payload = await gateway.quote(api, cfg, plan)
                    if previous == current:
                        result = await api.submit(payload, claim)
                        uid, state, warning = gateway.receipt(brand, result, current['total'])
                        stored = await asyncio.to_thread(self.store.record, code, uid, state, warning)
                        if not stored:
                            raise gateway.Problem(UNKNOWN)
            if previous != current:
                if await asyncio.to_thread(self.store.transition, code, 'checking', 'changed'):
                    await self.notify('复核时发现报价或餐品有变化，原确认已作废。请重新核对。')
                    replacement = await asyncio.to_thread(self.store.reserve, 'replace:' + code, plan)
                    if replacement:
                        await self.present(replacement, brand, current)
                return
        except Exception as exc:
            if await asyncio.to_thread(self.store.transition, code, 'submitting', 'unknown'):
                await self.notify(UNKNOWN)
            elif await asyncio.to_thread(self.store.transition, code, 'checking', 'stopped'):
                await self.notify('未下单。' + (gateway.explanation(exc) or '本次未能完成复核。'))
            elif not stored:
                row = await asyncio.to_thread(self.store.latest, code)
                if row and row['state'] == 'expired':
                    await self.notify('报价已过期，未下单。')
            if not stored:
                return
        if await self.notify(update(brand, state, warning)):
            await asyncio.to_thread(self.store.progress, code, state, reported=True)

    async def follow(self, row, requested=False):
        brand, code = row['brand'], row['code']
        state, warning = row['progress'], row['warning']
        note = ''
        if not gateway.done(state) or row.get('pocket_stage')=='held' or (requested and json.loads(row['summary']).get('treat')):
            try:
                cfg = await asyncio.to_thread(meal_setup.read, self.root, brand)
                if gateway.fingerprint(cfg) != json.loads(row['summary'])['binding']:
                    raise gateway.Problem(gateway.CHANGED)
                async with asyncio.timeout(32):
                    async with gateway.connect(cfg) as api:
                        current, payment = await gateway.track(api, row['external_id'])
                if current == '待核实':
                    raise gateway.Problem(gateway.UNAVAILABLE)
                state = current
                entry = await asyncio.to_thread(self.store.progress, code, state, payment=payment)
                if entry:
                    await self.refresh_wallet()
                    note = ('零花钱支出 ' + yuan(-entry['delta']) if entry['delta'] < 0 else '零花钱预留已解除')
                    if entry['delta'] > 0:
                        note = '零花钱退回 ' + yuan(entry['delta'])
                    note = '\n' + note + '，可用 ' + yuan(entry['available']) + '。'
            except Exception:
                if requested:
                    await self.notify('平台状态暂不可查，上次回执为“' + state + '”。请以官方应用为准。')
                    return
        if requested or note or state != row['reported']:
            if await self.notify(update(brand, state, warning) + note):
                await asyncio.to_thread(self.store.progress, code, state, reported=True)

    async def watch(self):
        while self.running:
            await asyncio.sleep(30)
            try:
                self.available = await asyncio.to_thread(meal_setup.enabled, self.root)
                await self.refresh_wallet()
                if self.available:
                    for row in await asyncio.to_thread(self.store.poll):
                        if row['brand'] in self.available:
                            await self.follow(row)
            except Exception as exc:
                LOG.warning('Meal status unavailable (%s)', type(exc).__name__)
