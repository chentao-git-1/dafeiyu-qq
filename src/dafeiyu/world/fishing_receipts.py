"""Fishing evidence shared by growth, plans and personal recollections."""
import re


UNCONFIRMED = re.compile(
    r"[「」“”『』\"？?\r\n]|如果|假如|要是|可能|预计|准备|正在|打算|开始|可以|希望|说|听见|"
    r"别人|朋友|[他她]|别的鱼|差点|差一点|险些|以为|本来|将要|计划|会钓|想钓|要钓|有机会|有望|还没等|没等到|提前|打断|取消|放弃")
EMPTY = re.compile(
    r"空竿|空杆|空钩|空手|钩上空空|什么也没有|没有鱼咬钩|没上钩|鱼跑了|脱钩|断线|无鱼获|"
    r"(?:没|未)(?:有)?(?:能|成功)?(?:钓到|钓上来|得到|收获|鱼获)|(?:钓|捞)不到|"
    r"(?:^|[：:]|(?:钓到|钓上来|得到|鱼获)(?:了|为)?)\s*[零〇0０]+\s*条")
NON_FISH = r"海草|水草|海带|旧鞋|塑料袋|空罐头|破靴子|鱼线|钓线|绳子"
BYCATCH = re.compile(r"钓鱼[：:][^。！？\n]{0,95}?(?:钓上来|钓到|勾上来|拉上来)了?"
                     r"(?:[一两三四五六七八九十1-9]\d*[缕团片根把个只条])?("+NON_FISH+r")[。！]?")
NEGATED = re.compile(r"没(?!多久)|未|不曾|并非|不是|无法|不能|失败|并不|不算|不一定")
OTHER = re.compile(r"(?:钓上来|钓到|得到|[缕团片根把个只条])了?\s*(?:"+NON_FISH+r")")
NUMBER = r"[1-9]\d{0,3}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九]"
COUNT = re.compile(r"(?:钓上来|钓到|得到)了?\s*("+NUMBER+r")\s*条")


def bycatch(text):
    if not (m:=BYCATCH.fullmatch(text)) or UNCONFIRMED.search(text) or NEGATED.search(text) or EMPTY.search(text):return
    return m[1]


def possible(text):
    """A veto only. Callers still need an authenticated result and positive evidence."""
    return not (UNCONFIRMED.search(text) or EMPTY.search(text) or NEGATED.search(text) or OTHER.search(text))


def quantity(text):
    """Read the fishing verb's quantity, not an unrelated cast or bait count."""
    if not (m:=COUNT.search(text)):return 0
    n=m[1].replace("两","二")
    if n.isdigit():return int(n)
    digits="零一二三四五六七八九"
    if "十" not in n:return digits.index(n)
    tens,ones=n.split("十")
    return 10*digits.index(tens or "一")+digits.index(ones or "零")


def caught(text):
    return quantity(text) if possible(text) else 0
