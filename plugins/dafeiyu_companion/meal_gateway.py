"""Private MCP client for two fixed services. Never installed as agent tools."""
import asyncio
from contextlib import asynccontextmanager
import datetime as dt
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import unicodedata

URLS = {'mcd': 'https://mcp.mcd.cn', 'luckin': 'https://gwmcp.lkcoffee.com/order/user/mcp'}
READ = {
    'mcd': {'delivery-query-addresses', 'delivery-query-stores', 'query-meals',
            'query-meal-detail', 'calculate-price', 'query-order'},
    'luckin': {'queryShopList', 'searchProductForMcp', 'queryProductDetailInfo',
               'switchProduct', 'previewOrder', 'queryOrderDetailInfo'},
}
CREATE = {'mcd': 'create-order', 'luckin': 'createOrder'}
NAMES = {'mcd': '麦当劳', 'luckin': '瑞幸'}
CHANGED = '配送地址或自提门店已变化，请在电脑上重新选择。'
UNAVAILABLE = '平台没有给出可核实的结果。'
MISMATCH = '商品、数量或规格没有核对上。'


class Problem(Exception):
    """Only fixed local explanations or validated short menu labels are user-visible."""


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def label(value, size=70):
    if (not isinstance(value, str) or not 0 < len(value.strip()) <= size
            or not value.isprintable() or re.search(r'(?i)https?://|www\.|\[CQ:|确认外卖|取消外卖|放弃外卖|\d{10,}', value)):
        raise Problem(UNAVAILABLE)
    return value.strip()


def identity(value):
    if type(value) not in (str, int) or not re.fullmatch(r'[\w.:=+/~-]{1,320}', str(value), re.ASCII):
        raise Problem(UNAVAILABLE)
    return str(value)


def money(value, *, cents=False):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or n < 0 or n > 10 ** 8:
            raise ValueError
        n = n if cents else n * 100
        if int(n) != n:
            raise ValueError
        return int(n)
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        raise Problem('平台报价的金额或单位无法核实。') from None


def _data(result):
    if getattr(result, 'isError', False):
        raise Problem('平台拒绝了请求，请检查授权或商品是否仍可用。')
    data = getattr(result, 'structuredContent', None)
    if data is None:
        texts = [p.text for p in result.content if p.type == 'text']
        try:
            blocks = [json.loads(s) for s in texts if s.strip()]
        except (ValueError, TypeError):
            raise Problem(UNAVAILABLE) from None
        data = blocks[0] if len(blocks) == 1 else blocks
    if isinstance(data, dict) and set(data) == {'result'}:
        data = data['result']
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise Problem(UNAVAILABLE) from None
    if isinstance(data, dict):
        if data.get('success') is False or data.get('isSuccess') is False:
            raise Problem('平台未能完成请求，请检查授权、商品和门店。')
        if 'data' in data:
            if ('code' in data and data.get('success') is not True and
                    str(data['code']).upper() not in ('0', '0000', '000000', '200', 'SUCCESS', 'OK')):
                raise Problem('平台未能完成请求，请检查账号授权。')
            data = data['data']
    if not isinstance(data, (list, dict)):
        raise Problem(UNAVAILABLE)
    return data


def _typed(value, spec, root):
    ref = spec.get('$ref', '')
    if ref.startswith('#/'):
        spec = root
        for part in ref[2:].split('/'):
            spec = spec[part]
    if 'anyOf' in spec:
        spec = next((s for s in spec['anyOf'] if s.get('type') != 'null'), {})
    if isinstance(value, dict):
        props = spec.get('properties', {})
        if set(spec.get('required') or ()) - value.keys():
            raise Problem('平台必填参数有变化，已停止。')
        if props and value.keys() - props.keys():
            raise Problem('平台不支持完整的餐品、地址或备注参数，已停止。')
        return {k: _typed(v, props.get(k, {}), root) for k, v in value.items()}
    if isinstance(value, list):
        return [_typed(v, spec.get('items', {}), root) for v in value]
    if spec.get('type') == 'string' and type(value) is int:
        return str(value)
    if spec.get('type') in ('integer', 'number') and isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return value


class Platform:
    def __init__(self, brand, session, schema):
        self.brand, self.session, self.schema = brand, session, schema

    def args(self, tool, payload):
        schema = self.schema[tool]
        if tool == 'create-order' and 'orderType' not in schema.get('properties', {}):
            payload = {k: v for k, v in payload.items() if k != 'orderType'}
        return _typed(payload, schema, schema)

    async def read(self, name, **args):
        if name not in READ[self.brand]:
            raise Problem('只允许查看订单和准备报价。')
        return _data(await self.session.call_tool(name, self.args(name, args)))

    async def submit(self, payload, claim):
        # Exactly one write tool, never pay, subscribe, redeem, cancel, or retry.
        tool = CREATE[self.brand]
        args = self.args(tool, payload)
        if not await claim():
            raise Problem('确认已失效或授权有变化。')
        return _data(await self.session.call_tool(tool, args))


@asynccontextmanager
async def connect(config):
    # Lazy imports keep MCP initialization off the chat path.
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    brand, token = config['brand'], config['token']
    if brand not in URLS or not isinstance(token, str) or not re.fullmatch(r'[!-~]{8,8192}', token):
        raise Problem('请在本机重新填写官方 MCP Token。')
    async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + token},
                                 follow_redirects=False, trust_env=False,
                                 timeout=httpx.Timeout(18, connect=6)) as client:
        async with streamable_http_client(URLS[brand], http_client=client) as (receive, send, _):
            async with ClientSession(receive, send) as session:
                await session.initialize()
                tools, cursor = {}, None
                for _ in range(6):
                    page = await session.list_tools(cursor=cursor)
                    tools.update((t.name, t.inputSchema) for t in page.tools)
                    cursor = page.nextCursor
                    if not cursor:
                        break
                if (READ[brand] | {CREATE[brand]}) - tools.keys():
                    raise Problem('账号未开放完整的查价、创建及查询工具，请检查官方授权。')
                yield Platform(brand, session, tools)


def explanation(exc):
    if isinstance(exc, Problem):
        return str(exc)
    for child in getattr(exc, 'exceptions', ()):
        if message := explanation(child):
            return message
    status = getattr(getattr(exc, 'response', None), 'status_code', None)
    if status in (400, 401, 403):
        return '平台未接受授权，请检查官方 MCP Token。'
    if status == 429:
        return '平台暂时繁忙，请稍后再试。'
    return ''


def rows(data, *fields):
    if isinstance(data, dict):
        for key in fields:
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    return data if isinstance(data, list) else []


async def destinations(api, config):
    """The full address is shown only to the owner's local picker over SSH."""
    choices = []
    if api.brand == 'mcd':
        source = rows(await api.read('delivery-query-addresses'), 'addresses')
        for a in source:
            if not a.get('addressId') or not a.get('fullAddress'):
                continue
            uid = identity(a['addressId'])
            fields = [uid, a['fullAddress'], a.get('contactName'), a.get('phone')]
            choices.append({'id': uid, 'pin': fingerprint(fields), 'title': str(a['fullAddress'])[:160] +
                            '  尾号' + re.sub(r'\D', '', str(a.get('phone', '')))[-4:]})
    else:
        args = {k: config[k] for k in ('longitude', 'latitude', 'deptName') if config.get(k) is not None}
        source = rows(await api.read('queryShopList', **args), 'shopList', 'list', 'shops', 'deptList')
        for shop in source:
            if not shop.get('deptId') or not shop.get('deptName'):
                continue
            uid = identity(shop['deptId'])
            name = label(shop['deptName'])
            address = str(shop.get('address') or '')
            choices.append({'id': uid, 'pin': fingerprint([uid, name, address]),
                            'name': name, 'title': name + '  ' + address[:120],
                            'start': shop.get('workTimeStart'), 'end': shop.get('workTimeEnd')})
    if not choices:
        raise Problem('未查到地址或门店，请先在官方应用保存地址或调整门店搜索条件。')
    return choices


async def destination(api, config):
    same = [c for c in await destinations(api, config)
            if c['id'] == config['id'] and c['pin'] == config['pin']]
    if len(same) != 1:
        raise Problem(CHANGED)
    return same[0]


def norm(name):
    text = unicodedata.normalize('NFKC', name.replace('™', '')).lower().strip()
    return re.sub(r'[\s®·•（）()【】「」\-]+', '', re.sub(r'\(原创\)$', '', text))


def match_product(products, wanted):
    name = norm(wanted)
    if not name:
        raise Problem(MISMATCH)
    exact = [p for p in products if norm(p['name']) == name]
    if len(exact) == 1:
        return exact[0]
    near = [p for p in products if name in norm(p['name']) or norm(p['name']) in name]
    # Never silently replace a sold-out choice, a size or a combo.
    choices = list(dict.fromkeys(p['name'] for p in near))[:4]
    tip = '，相近在售品有' + '、'.join(label(s, 48) for s in choices) if choices else ''
    raise Problem('没有唯一匹配到“' + label(wanted, 48) + '”' + tip + '。')


def verify_lines(actual, expected, keys):
    def pairs(seq):
        return sorted(tuple(identity(i[k]) for k in keys) for i in seq)
    if not isinstance(actual, list) or pairs(actual) != pairs(expected):
        raise Problem(MISMATCH)


def hours(start, end):
    if all(isinstance(v, str) and re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', v) for v in (start, end)):
        return start + '–' + end
    return ''


def pickup_hours(store):
    start, end = store.get('start'), store.get('end')
    span = hours(start, end)
    if not span or start == end:
        return
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime('%H:%M')
    opened = start <= now < end if start < end else now >= start or now < end
    if not opened:
        raise Problem('选定的瑞幸门店当前在营业时段之外，门店时间为 ' + span + '。没有预约。')


def mcd_lines(price, basket):
    """The service can include one packaging line, even for a single item."""
    items, charges = [], []
    for row in price['productList']:
        if row.get('productName') == '打包服务费':
            charges.append(row)
        else:
            items.append(row)
    verify_lines(items, basket, ('productCode', 'quantity'))
    total = money(price['price'], cents=True)
    fee = money(price['deliveryPrice'], cents=True)
    packing = money(price.get('packingPrice', 0), cents=True)
    if len(charges) > 1 or total < fee + packing:
        raise Problem(MISMATCH)
    if charges:
        charge = charges[0]
        original = money(price.get('packingOriginalPrice', packing), cents=True)
        if ('packingPrice' not in price or 'productPrice' not in price
                or money(charge.get('originalSubtotal'), cents=True) != original
                or money(charge.get('subtotal'), cents=True) not in (0, packing)
                or any(str(i['productCode']) == str(charge['productCode']) for i in basket)):
            raise Problem(MISMATCH)
    if 'productPrice' in price and total != money(price['productPrice'], cents=True) + fee + packing:
        raise Problem('餐品、配送和打包费用与总价不一致。')
    return {identity(i['productCode']): i for i in items}, total, fee, packing


async def mcd_quote(api, config, plan):
    dest = await destination(api, config)
    listings = await api.read('delivery-query-stores', addressId=dest['id'], beType=2)
    stores = [s for s in rows(listings, 'stores', 'storeList') if s.get('storeCode')
              and s.get('beCode') and s.get('storeName') and s.get('available') is not False]
    if not stores:
        raise Problem('当前地址暂无可配送的麦当劳。')
    opened = [s for s in stores if s.get('businessStatus') not in (False, 0, 'false', '0')]
    if not opened:
        spans = [hours(s.get('businessStartTime'), s.get('businessEndTime')) for s in stores]
        times = '、'.join(dict.fromkeys(s for s in spans if s))
        raise Problem('可配送的麦当劳目前都未营业。' + ('营业时段为 ' + times + '。' if times else '') + '没有预约。')
    # Read-only fallback across eligible stores. Never switch silently during checkout.
    error = None
    for shop in opened:
        try:
            return await mcd_store_quote(api, config, plan, shop, dest['id'])
        except Problem as exc:
            error = exc
    raise error


async def mcd_store_quote(api, config, plan, shop, address_id):
    where = dict(storeCode=identity(shop['storeCode']), beCode=identity(shop['beCode']),
                 orderType=2, beType=2)
    menu = (await api.read('query-meals', **where)).get('meals', {})
    available = [dict(name=p['name'], code=identity(k)) for k, p in menu.items()
                 if isinstance(p, dict) and p.get('name') and not p.get('soldOut')]
    basket, details_by_code = [], {}
    for item in plan['items']:
        product = match_product(available, item['name'])
        code = product['code']
        details = await api.read('query-meal-detail', code=code, **where)
        if identity(details['code']) != code:
            raise Problem(MISMATCH)
        # No withOrder, membership, wallet, coupon redemption or add-on sales.
        basket.append(dict(productCode=code, quantity=item['qty']))
        details_by_code[code] = details
    price = await api.read('calculate-price', **where, items=basket)
    priced, total, fee, packing = mcd_lines(price, basket)
    lines = []
    for item in basket:
        code = item['productCode']
        details = details_by_code[code]
        # The same SKU may read 薯条, 薯条中 and 中薯条 respectively.
        line = label(priced[code].get('productName') or details['name'])
        if details.get('rounds'):
            line += '（门店默认搭配）'
        lines.append([line, item['quantity'], fingerprint([details['name'], details.get('rounds') or []])])
    payload = dict(where, items=basket, addressId=address_id)
    return dict(store=label(shop['storeName']), mode='麦乐送到家 · ' + label(config['alias'], 12),
                lines=lines, total=total, fee=fee, packing=packing, coupons=0), payload


def attrs(product):
    for group in product.get('productAttrs') or []:
        for option in group.get('productSubAttrs') or []:
            yield group, option


async def drink(api, dept, item):
    found = await api.read('searchProductForMcp', deptId=dept, query=item['name'])
    products = [dict(name=p['productName'], product=p)
                for p in rows(found, 'list', 'products', 'productList') if p.get('productName')]
    picked = match_product(products, item['name'])['product']
    pid = int(identity(picked['productId']))
    if not picked.get('skuCode') or item['spec'] and not picked.get('productAttrs'):
        picked = await api.read('queryProductDetailInfo', deptId=dept, productId=pid)
    for selection in item['spec']:
        match = [(g, o) for g, o in attrs(picked) if norm(o['attributeName']) == norm(selection)]
        if len(match) != 1:
            raise Problem('门店没有唯一匹配的规格“' + label(selection, 18) + '”。')
        group, option = match[0]
        if option.get('selected'):
            continue
        if option.get('canSelected') == 0:
            raise Problem(MISMATCH)
        switch = dict(attributeId=group['attributeId'],
                      subAttr=dict(attributeId=option['attributeId'], operation=3))
        picked = await api.read('switchProduct', deptId=dept, productId=pid,
                                skuCode=identity(picked['skuCode']), attrOperationParam=switch,
                                amount=item['qty'])
    selected = [label(o['attributeName'], 30) for _, o in attrs(picked) if o.get('selected')]
    if (not set(map(norm, item['spec'])) <= set(map(norm, selected)) or
            int(identity(picked['productId'])) != pid):
        raise Problem(MISMATCH)
    return dict(productId=pid, amount=item['qty'], skuCode=identity(picked['skuCode'])), selected


async def luckin_quote(api, config, plan):
    if config.get('pickup') is not True:
        raise Problem('尚未启用瑞幸到店自提。')
    dest = await destination(api, config)
    pickup_hours(dest)
    dept = int(dest['id'])
    basket, choices = [], {}
    for item in plan['items']:
        product, selected = await drink(api, dept, item)
        basket.append(product)
        choices[product['skuCode']] = selected
    preview = await api.read('previewOrder', deptId=dept, productList=basket)
    if (identity(preview['shopInfo']['deptId']) != dest['id'] or preview.get('expressExpectTime')
            or preview.get('dispatchInfo') or preview.get('needPay') is False):
        raise Problem('取餐门店、取餐方式或付款要求无法确认。')
    actual = preview['productInfoList']
    verify_lines(actual, basket, ('productId', 'skuCode', 'amount'))
    lines = []
    for p in actual:
        desc = p.get('additionDesc') or '、'.join(choices[p['skuCode']])
        name = label(p['name']) + ('（' + label(desc, 110) + '）' if desc else '（默认规格）')
        lines.append([name, int(p['amount']), ''])
    coupons = preview.get('couponCodeList') or []
    if not isinstance(coupons, list):
        raise Problem(UNAVAILABLE)
    payload = dict(deptId=dept, productList=basket, longitude=config['longitude'], latitude=config['latitude'])
    if coupons:
        payload['couponCodeList'] = [identity(c) for c in coupons]
    total = money(preview['discountPrice'])
    if preview.get('payMoney') is not None and money(preview['payMoney']) != total:
        raise Problem('预览中的支付金额不一致。')
    return dict(store=label(preview['shopInfo']['deptName']), mode='到店自提 · 不配送',
                lines=lines, total=total, fee=None, coupons=len(coupons)), payload


async def quote(api, config, plan):
    if api.brand != plan['brand'] or api.brand != config['brand']:
        raise Problem(CHANGED)
    summary, payload = await (mcd_quote if api.brand == 'mcd' else luckin_quote)(api, config, plan)
    if summary['total'] <= 0:
        raise Problem('这笔订单没有需要本人支付的金额，未提交。')
    if plan['remark']:
        payload['remark'] = plan['remark']
    if plan.get('treat') is True:
        summary['treat'] = True
    # Only a digest is persisted. Contact IDs, coordinates, SKU and coupon codes
    # never enter the model, the QQ card or the quote database.
    summary.update(remark=plan['remark'], binding=fingerprint(config),
                   basket=fingerprint(api.args(CREATE[api.brand], payload)))
    return summary, payload


LK_STATUS = {10: '待付款', 20: '下单成功', 30: '制作中', 60: '等待取餐', 80: '已完成', 100: '已取消'}


def progress(brand, result):
    if brand == 'luckin':
        return LK_STATUS.get(int(result.get('orderStatus') or 0), '待核实')
    state = str(result.get('orderStatus') or '')
    if re.fullmatch(r'[\u4e00-\u9fff]{2,16}', state):
        return state
    return '待核实'


def done(status):
    return any(s in status for s in ('已取消', '已完成', '已送达', '已关闭', '已退款', '订单取消', '订单完成', '订单关闭'))


def receipt(brand, result, expected):
    uid = identity(result.get('orderIdStr') or result['orderId'])
    if not uid or uid == '0':
        raise Problem(UNAVAILABLE)
    state = progress(brand, result)
    if brand == 'luckin' and state == '待核实' and result.get('needPay') is True:
        state = '待付款'
    total = result.get('discountPrice' if brand == 'luckin' else 'realTotalAmount')
    warning = ''
    if total is not None and money(total) != expected:
        warning = '平台回执金额与报价不一致，请先不要支付，在官方应用核对。'
    elif result.get('needPay') is False:
        warning = '平台未要求付款，请在官方应用核查。'
    return uid, state, warning


def payment(brand, result):
    """Order creation, an amount by itself and casual chat never establish payment."""
    state = progress(brand, result)
    if state in ('已全额退款', '全额退款成功', '已全部退款'):
        return ('refunded', None)
    if state in ('已取消', '订单已取消', '已关闭', '订单已关闭', '订单取消', '订单关闭', '支付超时'):
        return ('cancelled', None)
    if (state not in ('已支付','支付成功','已付款','制作中','配餐中','正在制作','等待取餐','配送中',
                      '已送达','已完成','订单完成','订单已完成','已取餐','已取货','已签收')
            or result.get('needPay') is True):
        return None
    value = result.get('orderPayAmount' if brand == 'luckin' else 'realTotalAmount')
    try:
        amount = money(value)
    except Problem:
        return None
    return ('paid', amount) if amount > 0 else None


async def track(api, uid):
    tool = 'query-order' if api.brand == 'mcd' else 'queryOrderDetailInfo'
    result = await api.read(tool, orderId=identity(uid))
    if identity(result.get('orderIdStr') or result['orderId']) != uid:
        raise Problem(UNAVAILABLE)
    return progress(api.brand, result), payment(api.brand, result)
