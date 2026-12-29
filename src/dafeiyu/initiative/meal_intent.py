"""Optional owner-private meal plans. A plan never authorizes an order."""
import re
import unicodedata

READY = 'tinglan_meal_options'
CHOICE = 'tinglan_meal_choice'
QUEUED = 'tinglan_meal_queued'
BRANDS = {'麦当劳': 'mcd', '瑞幸': 'luckin', '瑞幸咖啡': 'luckin'}
LABELS = {'mcd': '麦当劳（麦乐送到家）', 'luckin': '瑞幸（仅到店自提）'}
CONTROL = re.compile(r'(确认外卖|放弃外卖|取消外卖)\s*([A-Fa-f0-9]{8})')
BLOCK = ('fishworld_manual_test', 'fishworld_manual_wake', 'cron_job', 'cron_payload','dafeiyu_resuming_private_chat',
         'dafeiyu_semantic_forgetting', 'dafeiyu_generation_failure_kind', 'dafeiyu_care_cancelled')


def hint(available, wallet=None):
    options = '、'.join(v for k, v in LABELS.items() if k in available)
    allowance = ''
    if wallet:
        def money(key):
            n = wallet[key]
            return f'{n // 100}.{n % 100:02d}'
        allowance = ('\n【你的私人零花钱】爸爸给你的人民币预算，本月发了' + money('monthly') +
                     '元，下月起每月' + money('upcoming') + '元，结余累积。余额' + money('balance') +
                     '元，其中预留' + money('held') + '元，可用' + money('available') +
                     '元。你自己决定攒着、计划用途或请爸爸。只和爸爸谈，不把预算当现金、模型饭钱或鱼世界货币。')
    if not options:
        return allowance
    if wallet:
        allowance += ('想请客才在 meal 内加 "treat":true，爸爸确认并实际付款后计入你的预算。'
                      '普通帮点省略 treat，不花零花钱。没收到记账回执别说已支付。')
    return ('\n【给爸爸的现实点餐】' + options +
            '。是否主动提、何时提、选什么和写什么备注都由你决定，结合他的口味和近况。想查价时在同一份最终 JSON 顶层加 '
            '"meal":{"brand":"品牌","items":[{"name":"具体餐品名","qty":1,"spec":[]}],"remark":"给商家的备注或空串"}。'
            '瑞幸 spec 可列温度甜度等，麦当劳用标准品名。备注最多50字，不写私人信息。不提就省略。'
            '发出后后台查价，只有爸爸在QQ私信逐单确认才提交，他自己付款。不猜价格、下单或送达结果，不代填确认码。'
            + allowance)


def _plain(s, size, empty=False):
    return (isinstance(s, str) and (empty or bool(s.strip())) and len(s) <= size
            and all(unicodedata.category(c) not in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp') for c in s)
            and not re.search(r'(?i)https?://|www\.|\[CQ:|确认外卖|取消外卖|放弃外卖|\d{7}|@|(?:\d[\s-]*){11}', s))


def extract(obj, available):
    """A malformed optional field must not cost the ordinary message."""
    value = obj.pop('meal', None) if isinstance(obj, dict) else None
    if (not isinstance(value, dict) or not available or value.keys() - {'brand', 'items', 'remark', 'treat'}
            or type(value.get('treat', False)) is not bool):
        return None
    brand = value.get('brand')
    key = BRANDS.get(brand.strip()) if isinstance(brand, str) else None
    if not key or key not in available:
        return None
    rows, note = value.get('items'), value.get('remark', '')
    if not _plain(note, 50, True) or not isinstance(rows, list) or not 1 <= len(rows) <= 10:
        return None
    items = []
    for item in rows:
        if not isinstance(item, dict) or item.keys() - {'name', 'qty', 'spec'}:
            return None
        name, qty, spec = item.get('name'), item.get('qty', 1), item.get('spec', [])
        if isinstance(spec, str):
            spec = [spec] if spec else []
        if (not _plain(name, 48) or type(qty) is not int or not 1 <= qty <= 99
                or not isinstance(spec, list) or len(spec) > 8
                or any(not _plain(s, 18) for s in spec) or key == 'mcd' and spec):
            return None
        items.append(dict(name=name.strip(), qty=qty, spec=[s.strip() for s in spec]))
    plan = dict(brand=key, items=items, remark=note.strip())
    if value.get('treat'):
        plan['treat'] = True
    return plan
