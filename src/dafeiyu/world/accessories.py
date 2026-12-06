"""The fish's worn accessories, distinct from shop stock and things held up to the camera."""
import re

SLOTS = re.compile(r"手套|围巾|帽子|耳罩")
EQUIP = re.compile(r"^(?:好的[，。]\s*)?你(?:已经)?(戴上|换上|系上|摘下|取下|脱下|解下)了([^，,。！；;\n]{1,46})(?=[。！]|$)")
NAME = re.compile(r"[\w·]{0,24}(?:手套|围巾|帽子|耳罩)")
CLEAR = {"无", "没有", "未佩戴", "没戴", "未穿戴"}


def change(command, raw):
    if not isinstance(command, str) or not command.startswith("acc-"):
        return None
    match = EQUIP.match(raw.strip().partition("\n")[0])
    if match:
        name = match[2].strip("「」“” ")
        if NAME.fullmatch(name):
            return ("accessory_off" if match[1] in ("摘下", "取下", "脱下", "解下") else "accessory_on", name)


def visible(facts):
    if not isinstance(facts, str):
        return None
    if facts.strip("。 ") in CLEAR:
        return {}
    items = {}
    for label in re.split(r"[、，,·；;]", facts):
        label = re.sub(r"[（(].*?[）)]", "", label).strip().removeprefix("戴着")
        name = NAME.fullmatch(label)
        if name:
            items[SLOTS.search(label)[0]] = label
    return items or None


def in_look(look):
    return "、".join(re.findall(r"(?:戴着|系着|佩戴(?:着)?)[「“]?([\w·]{0,24}(?:手套|围巾|帽子|耳罩))", look or ""))


def requested(text):
    if re.search(r"戴(?:着|上|在)|系(?:着|上|在)|穿戴|手上(?:的|那)", text or ""):
        return next(iter(SLOTS.findall(text)), "")
    return ""


def guidance(names, focus):
    directions = []
    for name in names:
        subject = "双手正戴着" if "手套" in name else "身上正戴着"
        detail = "，拇指单独，另外四指放在同一个指袋里" if "连指" in name else ""
        directions.append(subject + name + detail + "。")
    if focus:
        directions.append("让戴着的" + focus + "清晰入镜。")
    return "".join(directions)
