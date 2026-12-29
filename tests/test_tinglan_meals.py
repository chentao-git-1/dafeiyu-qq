"""Small offline order suite. No real users, providers, chat or merchant traffic."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

if len(sys.argv) > 1 and Path(sys.argv[1]).name == 'plugins':
    sys.path.insert(0, sys.argv.pop(1))
from dafeiyu_companion import meal_setup, meals, meal_gateway as gw, pocket
from dafeiyu_dialogue import world_activity
from dafeiyu.initiative import meal_intent as intent, spontaneous_policy, stickers
from dafeiyu.dialogue.generation import empty_learning

ORDER = dict(brand='麦当劳', items=[dict(name='麦香鱼', qty=1)], remark='祝爸爸周末愉快')
BRANDS = ('mcd', 'luckin')


def incoming(text):
    extra = {}
    raw = dict(self_id=meals.BOT, user_id=meals.OWNER, sender=dict(user_id=meals.OWNER),
               post_type='message', message_type='private', sub_type='friend', message_id=9,
               raw_message=text, message=[dict(type='text', data={'text':text})], time=int(time.time()))
    return NS(get_extra=extra.get, set_extra=extra.__setitem__, get_platform_id=lambda:'dafeiyu-qq',
              get_platform_name=lambda:'aiocqhttp', unified_msg_origin=meals.ORIGIN,
              is_private_chat=lambda:True, get_sender_id=lambda:meals.OWNER, message_str=text,
              message_obj=NS(raw_message=raw, message_id='9'))


class Shop:
    price = 2200
    timeout = False
    receipt = 0
    def __init__(self):
        self.writes = []
        self.calls = []

    @asynccontextmanager
    async def connect(self, cfg):
        key = cfg['brand']
        yield gw.Platform(key, self, {t:{} for t in gw.READ[key] | {gw.CREATE[key]}})

    async def call_tool(self, name, args):
        self.calls.append(name)
        if name in gw.CREATE.values():
            self.writes.append((name, args))
            if self.timeout:
                raise TimeoutError
            data = dict(orderId='receipt',orderStatus='待支付',realTotalAmount='22')
        elif name == 'delivery-query-addresses':
            data = dict(addresses=[dict(addressId='a',fullAddress='测试小区测试楼')])
        elif name == 'delivery-query-stores':
            data = [dict(storeName='闭店',storeCode='000',beCode='F',businessStatus=False),
                    dict(storeName='测试店', storeCode='001', beCode='F',businessStatus=True)]
        elif name == 'query-meals':
            data = dict(meals={'111':dict(name='麦香鱼')})
        elif name == 'query-meal-detail':
            data = dict(code='111', name='麦香鱼',rounds=[])
        elif name == 'calculate-price':
            charge = dict(productCode='packing',productName='打包服务费',quantity=8,originalSubtotal=80,subtotal=0)
            data = dict(price=self.price,deliveryPrice=600,productPrice=self.price-680,
                        packingPrice=80,packingOriginalPrice=80,productList=[*args['items'],charge])
        elif name == 'query-order':
            data = dict(orderId='receipt',orderStatus='已送达', realTotalAmount='21.50')
        elif name == 'queryShopList':
            data = [dict(deptName='路口店',deptId=23,address='测试路口')]
        elif name in ('searchProductForMcp', 'switchProduct'):
            hot = name == 'switchProduct'
            data = dict(productId=13, productName='生椰拿铁（原创）',skuCode='hot' if hot else 'ice',
                        productAttrs=[dict(attributeId=2,productSubAttrs=[dict(attributeName='热',
                                        attributeId=11,selected=hot,canSelected=1)])])
        elif name == 'previewOrder':
            data = dict(shopInfo=dict(deptId=23,deptName='路口店'),discountPrice=9.9,
                        productInfoList=[dict(name='生椰拿铁', **args['productList'][0])],couponCodeList=['fixture'])
        else:
            raise AssertionError(name)
        return NS(isError=False, structuredContent=None, content=[NS(type='text',
                  text=json.dumps(dict(success=True, code=200, data=data)))])


class MealChecks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'meals'
        self.shop = Shop()
        fake = patch.object(gw,'connect',self.shop.connect)
        fake.start()
        self.addCleanup(fake.stop)
        self.service = meals.Meals(None,self.root)
        self.service.notify = AsyncMock(side_effect=self.send)
        self.sent = []
        await self.setup_brand('mcd')
        await self.service.start()
        self.addAsyncCleanup(self.service.close)
        self.assertTrue(self.service.running)
        self.plan = intent.extract(dict(meal=ORDER), BRANDS)

    async def setup_brand(self, key):
        args = dict(brand=key,token='dummy-credential',longitude=120,latitude=30,alias='家',pickup=True)
        option = (await meal_setup.setup(dict(action='list',**args),self.root))['options'][0]
        await meal_setup.setup(dict(action='save',**args,id=option['id'],pin=option['pin']), self.root)

    async def send(self, body):
        self.sent.append(body)
        return str(len(self.sent))

    async def test_intent_private_and_proactive(self):
        e = incoming('周末好')
        e.set_extra(intent.READY, BRANDS)
        e.set_extra(stickers.READY, True)
        obj = dict(focus=['social'],expression='happy',reply='想给你挑份午饭',claims=[],
                   learning=empty_learning(),meal=ORDER,meme='端汉堡')
        self.assertEqual(world_activity.parse_scoped(e,json.dumps(obj)).reply, obj['reply'])
        self.assertEqual((e.get_extra(intent.CHOICE),e.get_extra(stickers.CHOICE)),(self.plan,'端汉堡'))
        world_activity.parse_scoped(e,json.dumps(dict(obj,meal=dict(ORDER,action='pay'))))
        self.assertIsNone(e.get_extra(intent.CHOICE))
        source = dict(id='c1',kind='life',day='2026-12-24',note='吃午饭')
        raw = dict(candidate_id='c1',text=obj['reply'],source_quote='吃午饭',reason='分享', related_message_ids=[],
                   activity_day=source['day'],meal=ORDER,await_reply=False)
        provider=NS(text_chat=AsyncMock(return_value=NS(completion_text=json.dumps(raw))))
        selection = dict(available=BRANDS)
        await spontaneous_policy.choose_initiative(provider,[source],[],[],source['day'],meal=selection)
        self.assertEqual(selection['choice'], self.plan)
        provider.text_chat.assert_awaited_once()
        self.assertFalse(self.shop.writes)

    async def test_approval_and_delivery(self):
        s = self.service
        await s.propose('chat:one',self.plan)
        await s.propose('chat:one',self.plan)
        self.assertEqual(len(self.sent),1)
        self.assertIn('22.00 元',self.sent[0])
        self.assertIn('打包费 0.80 元', self.sent[0])
        self.assertIn('测试店', self.sent[0])
        with self.assertRaises(gw.Problem):
            gw.mcd_lines({'productList':[{'productCode':'extra','quantity':1}]},[])
        self.assertNotIn('小区',self.sent[0])
        self.assertFalse(self.shop.writes)
        code = s.store.latest()['code']
        body = '确认外卖 ' + code
        self.assertIsNone(meals.command(incoming('好的')))
        for override in (dict(message_type='group'),dict(user_id='other'),dict(raw_message='没问题'),
                         dict(message=[dict(type='reply')]),dict(time=int(time.time())-180)):
            event = incoming(body)
            event.message_obj.raw_message.update(override)
            self.assertIsNone(meals.command(event))
        event = incoming(body)
        event.set_extra('fishworld_wake_id','w')
        self.assertIsNone(meals.command(event))
        cmd = meals.command(incoming(body))
        await asyncio.gather(s.handle(*cmd),s.handle(*cmd))
        self.assertEqual(len(self.shop.writes),1)
        name, payload = self.shop.writes[0]
        self.assertEqual((name,payload['addressId'],payload['remark']), ('create-order','a',ORDER['remark']))
        self.assertNotIn('withOrder',payload)
        self.assertEqual(payload['storeCode'],'001')
        self.assertEqual(len(payload['items']),1)
        await s.handle('status',code,'11',int(time.time()))
        self.assertIn('已送达',self.sent[-1])
        self.assertFalse(s.store.poll())

    async def test_reprice_expire_timeout_and_restart(self):
        s = self.service
        await s.propose('chat:two',self.plan)
        code = s.store.latest()['code']
        self.shop.price += 1
        await s.handle('confirm',code,'22',int(time.time()))
        self.assertEqual(s.store.latest(code)['state'],'changed')
        replacement = s.store.latest()['code']
        self.assertNotEqual(code,replacement)
        await s.handle('cancel',replacement,'23',int(time.time()))
        await s.handle('confirm',replacement,'24',int(time.time()))
        await s.propose('chat:expired',self.plan)
        code = s.store.latest()['code']
        s.store.clock = lambda:time.time()+700
        await s.handle('confirm',code,'25',int(time.time()))
        self.assertEqual(s.store.latest()['state'],'expired')
        s.store.clock = time.time
        self.assertFalse(self.shop.writes)
        self.shop.timeout = True
        await s.propose('chat:three',self.plan)
        code = s.store.latest()['code']
        await s.handle('confirm',code,'26',int(time.time()))
        s.store.boot()
        await s.handle('confirm',code,'27',int(time.time()))
        self.assertEqual(s.store.latest()['state'],'unknown')
        self.assertEqual(len(self.shop.writes),1)

    async def test_pickup_pinned_or_disabled(self):
        await self.setup_brand('luckin')
        s = self.service
        plan = intent.extract({'meal':dict(brand='瑞幸',items=[dict(name='生椰拿铁',spec=['热'])])}, BRANDS)
        await s.propose('chat:four',plan)
        row = s.store.latest()
        self.assertEqual(row['state'],'offered')
        self.assertIn('到店自提',self.sent[-1])
        self.assertIn('热',self.sent[-1])
        self.assertIn('9.90 元',self.sent[-1])
        with self.assertRaises(gw.Problem):
            gw.match_product([dict(name='生椰拿铁（大杯）')],'生椰拿铁')
        self.assertNotIn('fixture',row['summary'])
        self.assertNotIn('dummy-credential',row['summary'])
        await meal_setup.setup(dict(action='remove',brand='luckin'),self.root)
        await s.handle('confirm',row['code'],'28',int(time.time()))
        self.assertFalse(self.shop.writes)
        self.assertEqual(s.store.latest()['state'],'stopped')

    async def test_calendar_and_settings(self):
        import datetime as dt
        dec = dt.datetime(2026,12,31,23,59,tzinfo=pocket.TZ).timestamp()
        store = self.service.store
        with patch.object(pocket,'time',NS(time=lambda:dec)):
            request = dict(action='wallet_start',units=10000,month='2026-12')
            view = (await meal_setup.setup(request,self.root))['wallet']
            self.assertEqual(view['balance'],10000)
            with self.assertRaises(gw.Problem):
                await meal_setup.setup(request,self.root)
            await meal_setup.setup(dict(action='wallet_rate',units=7000,month='2026-12',previous=10000),self.root)
        store.clock = lambda:dec + 59
        self.assertEqual(store.wallet()['monthly'],10000)
        store.clock = lambda:dec + 60
        self.assertEqual(store.wallet()['balance'],17000)
        store.boot()
        self.assertEqual(store.wallet()['balance'],17000)
        store.clock = lambda:dt.datetime(2027,3,3,tzinfo=pocket.TZ).timestamp()
        self.assertEqual(store.wallet()['available'],31000)
        self.assertEqual(len(store.wallet(details=True)['history']),4)

    async def test_allowance_only_on_verified_treat(self):
        s = self.service
        await meal_setup.setup(dict(action='wallet_start',units=3000,month=pocket.period(time.time())),self.root)
        await s.refresh_wallet()
        self.assertIn('30.00',intent.hint(BRANDS,s.wallet))
        self.assertEqual(meals.command(incoming('零花钱明细'))[0],'statement')
        self.assertIsNone(meals.command(incoming('给你加100元')))
        plan = intent.extract(dict(meal=dict(ORDER,treat=True)),BRANDS)
        await s.propose('my:1',plan)
        first = s.store.latest()['code']
        await s.propose('my:2',plan)
        second = s.store.latest()['code']
        self.assertIn('听澜请客',self.sent[-1])
        self.assertEqual(s.store.wallet()['held'],0)
        await s.handle('confirm',first,'301',int(time.time()))
        await s.handle('confirm',second,'302',int(time.time()))
        self.assertEqual(len(self.shop.writes),1)
        self.assertNotIn('treat',self.shop.writes[0][1])
        self.assertEqual(s.store.wallet()['held'],2200)
        self.assertEqual(s.store.wallet()['balance'],3000)
        self.assertEqual(s.store.latest(second)['state'],'stopped')
        await s.handle('status',first,'303',int(time.time()))
        await s.handle('status',first,'304',int(time.time()))
        self.assertEqual(s.store.wallet()['available'],850)
        self.assertEqual(s.store.wallet()['held'],0)
        self.assertEqual(len(s.store.wallet(details=True)['history']),2)
        update = dict(action='wallet_reconcile',code=first,revision=1,units=1000)
        await meal_setup.setup(update,self.root)
        with self.assertRaises(gw.Problem):
            await meal_setup.setup(update,self.root)
        await s.handle('status',first,'305',int(time.time()))
        self.assertEqual(s.store.wallet()['balance'],2000)
        self.assertIsNone(gw.payment('mcd',dict(orderStatus='待支付',realTotalAmount='22')))
        self.assertEqual(gw.payment('luckin',dict(orderStatus=80,orderPayAmount=10.5)),('paid',1050))
        self.assertEqual(gw.payment('luckin',dict(orderStatus=100)),('cancelled',None))


if __name__ == '__main__':
    unittest.main()
