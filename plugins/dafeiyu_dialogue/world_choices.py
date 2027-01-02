"""Resolve displayed FishWorld choices using the public map and the fish's current native menu."""
import asyncio
import re
import time
from collections import defaultdict

import aiohttp

from .current_activity import ENTRY
from dafeiyu.world import garden
from dafeiyu.world.action_checks import Options
from dafeiyu.world.home_storage import unavailable_meals


MAP_URL = "https://api.yuyuworld.com/v1/public/map"
# Only city-confirmed aliases, and only while the published ID/name pair
# still agrees. New IDs and the current room list take precedence.
PLACE_ALIASES = {"langhua-burger":("burger","浪花汉堡"),"沙滩":("newtown-beach","听澜沙滩")}
IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]*")
MENU_HEADER = re.compile(r"[^（(：:【】#“”「」<>]{1,30}[（(][^\n]*[）)][:：]")
PLATE = re.compile(r"· (.+?) (eat-dish-\d+(?:、eat-dish-\d+)*) —— (.+)")


class PublicMap:
    def __init__(self):
        self.rows = {}
        self.etag = ""
        self.valid_until = self.retry_after = 0

    async def read(self, session):
        now = time.monotonic()
        if now < self.valid_until:
            return self.rows
        if session is None or now < self.retry_after:
            return {}
        # Callers hold the bound action lock. The public endpoint needs no credentials.
        self.retry_after = now + 30
        headers = {"If-None-Match": self.etag} if self.etag else {}
        try:
            async with session.get(MAP_URL, headers=headers, allow_redirects=False,
                                   timeout=aiohttp.ClientTimeout(total=3)) as response:
                if response.status == 200:
                    data = await response.json(content_type=None)
                    groups = {}
                    for group in ("places", "regions"):
                        rows = [(r["id"], r["name"]) for r in data[group]]
                        if not rows or not all(isinstance(i,str) and IDENTIFIER.fullmatch(i) and
                                               isinstance(n,str) and n for i,n in rows):
                            return {}
                        groups[group] = rows
                    self.rows, self.etag = groups, response.headers.get("ETag", "")
                elif response.status != 304 or not (self.rows and self.etag):
                    wait = response.headers.get("Retry-After", "")
                    if wait.isdecimal():
                        self.retry_after = now + int(wait)
                    return {}
                age = re.search(r"(?:^|,)\s*max-age=(\d+)", response.headers.get("Cache-Control",""))
                self.valid_until = now + (int(age[1]) if age else 300)
                self.retry_after = 0
                return self.rows
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError, OSError):
            return {}

    async def resolve(self, session, group, value):
        rows = (await self.read(session)).get(group, ())
        if any(code == value for code, _ in rows):
            return value, ""
        exact = [(code, name) for code, name in rows if name == value]
        if group=="places" and not exact and (alias:=PLACE_ALIASES.get(value)):
            if (alias in rows and sum(n==alias[1] for _,n in rows)==1
                    and (IDENTIFIER.fullmatch(value) or sum(value in n for _,n in rows)==1)):
                return alias[0],""
        if not exact and group == "regions" and IDENTIFIER.fullmatch(value):
            # A region only filters a read. Never expand a prefix into a journey.
            exact = [(code, name) for code, name in rows if code.startswith(value)]
        if len(exact) == 1:
            return exact[0][0], ""
        options = exact or [(code, name) for code, name in rows if name.partition("（")[0] == value]
        if options:
            return value, "请从鱼世界地图里选具体编号：" + "、".join(f"{n} {c}" for c,n in options)
        if group=="places" and len(value)>=2 and not IDENTIFIER.fullmatch(value):
            related=[(c,n) for c,n in rows if value in n]
            if related:
                return value,"地图上有相关地点，请自己选确切的目的地："+"、".join(
                    f"{n} {c}" for c,n in related[:8])
        return value, ""


class NativeMenu:
    def __init__(self, text, *, full=False):
        self.options = Options(text)
        self.full = full
        self.names = defaultdict(dict)
        self.families = defaultdict(dict)
        for code,product in self.options.products.items():
            self.add(product.name,code,"")
        self.local_places = set()
        self.takeaways = set()
        self.meal_actions = set()
        self.cancel_actions = set()
        self.garden = {}
        self.field_rows = {}
        self.pests = None
        # FishWorld lists these whole-garden verbs inline, next to the
        # numbered plot operations. A shop can be present on the same page.
        tasks = [line for line in text.splitlines() if line.startswith("地里的活（world_do") and "）：" in line]
        if len(tasks) == 1:
            unit = re.search(r"浇水 water、除草 weed、捉虫 bug（几畦一起）", tasks[0])
            if unit:
                self.garden = {"浇水":"water", "除草":"weed", "捉虫":"bug"}
                for label,code in self.garden.items():
                    self.add(label,code,"")
                # A forecast can guide a choice without changing any action guard.
                plots = [line for line in text.splitlines() if re.fullmatch(r"· \d+ 号畦：.{1,300}",line)]
                self.field_rows=garden.plots(text)
                if any(re.search(r"有(?:了|几只)?(?:蚜|菜青|小)?虫|虫害严重|爬着.{0,6}虫|长虫",line)
                       and not re.search(r"没有|没见|未见|无虫",line) for line in plots):
                    self.pests=True
                elif any(re.fullmatch(r"(?:地里|菜地里|几畦地里)(?:没看见|没有|未见)(?:虫|虫害|虫子)[。！]?",line)
                         for line in text.splitlines()):
                    self.pests=False
        self.body = ""
        for line in text.splitlines()[1:]:
            if not line.startswith(("你在：","在做：","同时：","同行：","身体：")):
                break
            if line.startswith("身体："):
                self.body = line[3:].split(" · ")[0].strip()
                break
        self.packed_names = {}
        self.plates = defaultdict(dict)
        self.unfit_plates = unavailable_meals(text) if "eat-" in text else set()
        self.food_checked = full
        section = prefix = ""
        native_actions = False
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                section = prefix = ""
                continue
            if raw == line and line.endswith(("）：", "):")):
                section = prefix = ""
                native_actions = line in ("在这里能做（world_do）：","当前行程（world_do）：","当前用餐（world_do）：")
                if not MENU_HEADER.fullmatch(line):
                    continue
                if "world_go" in line and ("房间名" in line or "块" in line):
                    section = "rooms" if "房间名" in line and "world_do" in line else "local"
                elif line.startswith("能吃的（world_do"):
                    section = "food"
                    self.food_checked = True
                elif "world_do" in line:
                    family = re.search(r"world_do\s*填\s*([a-z][a-z0-9-]*-)\s*加", line)
                    if family:
                        section, prefix = "family", family[1]
                    elif not re.search(r"加.{0,10}(?:id|编号)|现在做不了", line):
                        section = "actions"
                continue
            if section in ("rooms","local") and line.startswith("· ") and (
                    "：" in line or section=="local" and re.fullmatch(r"· [\w·（） -]{1,42}(?: —— [^<>]{1,180})?",line)):
                self.local_places.add(line[2:].partition("：")[0].partition(" —— ")[0].strip())
                # A room can explicitly list a verb and its ID even while the fish
                # is elsewhere. Furniture descriptions without an action ID do not count.
                if section == "rooms":
                    for label,code in re.findall(r"(?:（|、)([^（），、：\s]+)\s+([a-z][a-z0-9-]*)(?=[）、])",line):
                        self.add(label,code,"")
            elif section == "food" and (plate := PLATE.fullmatch(line)):
                label, ids, detail = plate.groups()
                for code in ids.split("、"):
                    self.plates[label][code] = detail
                    self.add(label, code, "")
            elif section in ("actions","family","food") and (row := ENTRY.fullmatch(line)):
                label, code, _ = row.groups()
                self.add(label, code, prefix)
                if native_actions and section == "actions":
                    self.cancel_actions.add(code)
                if (re.match(r"^(?:吃|来吃|享用)|^买一份.+趁热吃$", label)
                        and not re.search(r"打包|带走|喂|给", label)):
                    self.meal_actions.add(code)
                if "能打包" in re.split(r"[，,；;]\s*",row[3] or ""):
                    self.takeaways.add("take-"+code)
                    offer=re.fullmatch(r"买一份(.+?)趁热吃",label)
                    if offer:self.packed_names["take-"+code]=offer[1]
                elif code.startswith("take-") and "打包" in label:
                    self.takeaways.add(code)
            elif section == "family" and line.startswith(("会做、现在差东西的：", "现在能做的：")):
                missing = line.startswith("会做、现在差东西的：")
                for label, code, detail in re.findall(
                        r"(?:^|、)([^（），、：\s]+)\s+([a-z0-9-]+)(?:（([^（）]*)）)?",line.partition("：")[2]):
                    self.add(label, code, prefix, detail if missing else "")
            elif raw == line and not line.startswith("· "):
                section = prefix = ""

    def explicit_nonfood(self, action):
        return action not in self.takeaways and any(action in codes for codes in self.names.values())

    def add(self, label, code, prefix, reason=""):
        if code == "cook-" or prefix and (not code.startswith(prefix) or code == prefix):
            return  # Only use complete IDs explicitly displayed by the native tool.
        self.names[label][code] = reason
        if prefix:
            self.families[prefix][code] = (label, reason)

    def cooking_choice(self, dish):
        recipes = self.families.get("cook-", {})
        matches = [(code, reason) for code, (label, reason) in recipes.items() if dish in (label, code)]
        if len(matches) == 1:
            code, reason = matches[0]
            return (None, f"厨房菜单写着「{dish}」{reason}。") if reason else (code, "")
        if recipes:
            available = [f"{label} {code}" for code, (label, reason) in recipes.items() if not reason]
            if available:
                return None, "请从厨房菜单选一道，用完整编号做饭。现在能做：" + "、".join(available[:8])
            return None, "厨房这页的菜都缺材料。可以看看现成的饭菜，或按缺的材料另作打算。"
        if "厨房" in self.local_places:
            return None, '这里显示的是灶台入口。想做饭可以先用 world_go(place="厨房")，到了用 world_now(full=true) 看菜名和完整编号。'
        return None, "做饭要填厨房菜单上的完整编号。先用 world_now(full=true) 看当前房间和能做的菜。"

    def carried_counts(self):
        return {label: count for label, plates in self.plates.items()
                if (count := sum("带在身上" in detail for detail in plates.values()))}

    def ready_meals(self):
        meals = defaultdict(dict)
        for label, plates in self.plates.items():
            safe={k:v for k,v in plates.items() if k not in self.unfit_plates}
            if safe:meals[label.removesuffix("（好吃）")].update(safe)
        return meals

    @staticmethod
    def describe_plates(label, plates):
        groups = defaultdict(list)
        for code, detail in plates.items():
            condition = next((word for word in ("保温", "凉了", "带在身上") if word in detail), "")
            groups[condition].append(code)
        return label + " " + "、".join(f"{len(ids)} 盘{condition}（{ids[0]}）" for condition, ids in groups.items())

    def cooking_stock_note(self, action, running, now, *, new_batch):
        recipe = self.families.get("cook-", {}).get(action)
        label = recipe[0] if recipe else ("白米饭" if action == "cook-white-rice" else "")
        plates = self.ready_meals().get(label)
        if plates and not new_batch:
            return ("能吃的菜单上已有" + self.describe_plates(label, plates) +
                    "。想用现成的就选菜单上那一盘；想热饭先看厨房有没有加热选项。确实另做一锅时用 repeat_for 写下缘由。")
        task = "做" + label
        if label and not new_batch and task in running and (running[task] is None or now < running[task]):
            return f"锅里还在做{label}，可以等这锅做好。确实要另做一批时用 repeat_for 写下缘由。"
        if action == "cook-white-rice" and not self.food_checked:
            return "开新锅前先用 world_now(full=true) 看「能吃的」里还有几盘米饭。"
        return ""

    def resolve(self, value, shown):
        if value in ("cook-", "做饭"):
            return self.cooking_choice(None)
        recipe = self.families.get("cook-", {}).get(value)
        if recipe and recipe[1]:
            return value, f"本轮菜单写着「{recipe[0]} {value}」{recipe[1]}。"
        if any(value in codes for codes in self.names.values()):
            return value, ""  # A native ID always keeps its original meaning.
        if (m:=re.fullmatch(r"(water|weed|bug)-\d+",value)) and m[1] in self.garden.values():
            return value, f"地里的活只列了 {m[1]}，会一起处理几畦，不能指定一畦。尚未执行，由你决定是否一起做。"
        if value in ("cast", "cast-", "甩一竿", "抛竿") and self.options.fishing:
            return value, self.options.bait_choices()
        product = self.options.product(value)
        if product != value and value not in self.names:
            return product, ""
        matches = self.names.get(value, {})
        if len(matches) == 1:
            code, reason = next(iter(matches.items()))
            if reason:
                return value, f"本轮菜单写着「{value} {code}」{reason}。"
            return code, ""
        if matches:
            return value, f"本轮菜单有多个「{value}」，请选具体编号：" + "、".join(matches)
        for prefix, rows in self.families.items():
            if value.startswith(prefix) and value not in rows and value not in shown:
                # Show the evidence once. An off-screen or newly available native ID
                # can still be used explicitly; this snapshot is not an allowlist.
                shown.add(value)
                terms = set(value[len(prefix):].split("-"))
                ranked = sorted(rows, key=lambda code: (-len(terms.intersection(code[len(prefix):].split("-"))),
                                                        bool(rows[code][1])))
                options = [f"{rows[c][0]} {c}" + (f"（{rows[c][1]}）" if rows[c][1] else "") for c in ranked[:6]]
                return value, "这页菜单没有列出该编号。可按原名或编号选：" + "、".join(options)
        if not IDENTIFIER.fullmatch(value) and value not in shown:
            shown.add(value)
            return value, "这页菜单没有匹配到该动作名。可重新查看 world_now，或使用已知的完整编号。"
        return value, ""
