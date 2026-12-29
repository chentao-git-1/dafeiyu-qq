"""Turn dated FishWorld observations into lighting directions for one exposure."""
from datetime import datetime, timedelta
import logging
import re

from .observation import SHANGHAI, WORLD_TIME


_PHASES = {
    "night": "夜晚", "midnight": "夜晚", "夜晚": "夜晚", "夜间": "夜晚", "深夜": "夜晚",
    "dawn": "黎明", "sunrise": "黎明", "黎明": "黎明", "清晨": "清晨",
    "morning": "上午", "上午": "上午", "noon": "正午", "中午": "正午",
    "day": "白天", "daytime": "白天", "白天": "白天", "afternoon": "下午", "下午": "下午",
    "sunset": "黄昏", "dusk": "黄昏", "twilight": "晨昏", "黄昏": "黄昏", "傍晚": "黄昏",
    "evening": "晚间", "晚上": "晚间",
}
_SEASONS = {"spring": "春季", "summer": "夏季", "autumn": "秋季", "fall": "秋季", "winter": "冬季"}
_SKY = re.compile(r"(?:晴朗?|少云|多云|阴天?|阴沉|小雨|细雨|毛毛雨|中雨|大雨|暴雨|阵雨|雷阵雨|雷雨|雨夹雪|"
                  r"雨|小雪|中雪|大雪|阵雪|暴雪|雪|薄雾|浓雾|大雾|雾|霾|雾霾|沙尘|扬沙|晴间多云|晴转多云)")
_HEADER = re.compile(r"(?P<sky>\S{1,12})(?:\s+(?P<temp>-?\d{1,2}(?:\.\d)?)\s*(?:°C|℃))?")


def state_weather(data):
    """Project only allowlisted native values. No names, location text or model output."""
    weather = data.get("weather")
    weather = weather if isinstance(weather, dict) else {}
    result = {}
    raw_phase = str(data.get("phase", "")).strip().lower()
    phase = _PHASES.get(raw_phase)
    if phase:
        result["phase"] = phase
        result["phase_key"] = raw_phase
    season = str(data.get("season") or weather.get("season") or "").strip().lower()
    if season in _SEASONS:
        result["season"] = _SEASONS[season]
    elif re.fullmatch("[春夏秋冬][季天]?", season):
        result["season"] = season[0] + "季"
    sky = weather.get("sky")
    if isinstance(sky, str) and _SKY.fullmatch(sky.strip()):
        result["sky"] = sky.strip()
    temp = weather.get("temp")
    if type(temp) in (int, float) and -90 <= temp <= 65:
        result["temp"] = temp
    return result


def overview_weather(raw):
    """Only the first native world_now line can supply fallback weather."""
    stamp, _, sky = raw.partition("\n")[0].partition(" · ")
    clock = WORLD_TIME.fullmatch(stamp.strip())
    if not clock:
        return {}
    sample = {"minute": clock[1] + " " + clock[2]}
    match = _HEADER.fullmatch(sky.strip())
    if match:
        sample.update(state_weather({"weather": {"sky": match["sky"],
                      "temp": float(match["temp"]) if match["temp"] else None}}))
    return sample


def _season(month):
    return ("冬季", "春季", "夏季", "秋季")[month % 12 // 3]


def _estimate_phase(local, season):
    # Broad artistic transition windows, used only when the world supplies no phase.
    dawn, dusk = {"冬季": (390, 990), "夏季": (285, 1110),
                  "春季": (330, 1050), "秋季": (345, 1035)}[season]
    minute = local.hour * 60 + local.minute
    if minute < dawn or minute >= dusk + 60:
        return "夜晚"
    if minute < dawn + 45:
        return "黎明"
    if minute >= dusk:
        return "黄昏"
    return "上午" if minute < 660 else "正午" if minute < 840 else "下午"


def diary_light(day, record):
    """A dated diary panel belongs to its recorded moment, never the publish hour."""
    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return ""
    if not re.match(r"^\d{2}:\d{2}\s", record):
        return ""
    try:
        moment = datetime.fromisoformat(day + "T" + record[:5])
    except ValueError:
        return ""
    season = _season(moment.month)
    phase = _estimate_phase(moment, season)
    return (f"\n按此处记录的日期和时间估计光照：{season}，{phase}。"
            "仅采用这一刻有记录的天气。"
            + ("户外为深色夜景，室内靠灯光照明，窗外无日照。" if phase == "夜晚" else "按当时的天色安排环境光。"))


def capture(view, facts, observed, now):
    """Resolve once, at shutter time. Never take the host's UTC hour as the local hour."""
    local = datetime.fromtimestamp(now, SHANGHAI)
    weather = {}
    source = "北京时间估计"
    header = facts.get("photo_weather") or {}
    if observed and -10 <= now - observed <= 90:
        seen = datetime.fromtimestamp(observed, SHANGHAI)
        for offset in (0, -1, 1):
            minute = seen + timedelta(minutes=offset)
            if minute.strftime("%m-%d %H:%M") == header.get("minute") and minute.date() == local.date():
                local, source = minute, "鱼世界概况"
                weather.update(header)
                break
    if isinstance(view.get("photo_weather"), dict):
        try:
            stamp = datetime.fromisoformat(view["time"])
            if stamp.tzinfo and -10 <= now - stamp.timestamp() <= 90:
                local, source = stamp.astimezone(SHANGHAI), "鱼世界状态"
                weather.update(view["photo_weather"])
        except (KeyError, ValueError, TypeError, OverflowError):
            pass
    season = weather.get("season") or _season(local.month)
    phase = weather.get("phase")
    # World twilight is bidirectional. Resolve it at the dated exposure,
    # never at the later generation or publication time. Keep genuine
    # city twilight through winter even outside the estimated window.
    morning = local.hour < 12
    if phase in ("晨昏", "黄昏", "黎明", "清晨"):
        if 3 <= local.hour < 10:
            phase = "清晨" if phase == "清晨" else "黎明"
        elif 15 <= local.hour < 23:
            phase = "黄昏"
        else:
            phase = None
    elif ((phase=="上午" and not morning) or (phase in ("下午","晚间") and morning)
          or (phase=="正午" and not 10<=local.hour<=14)
          or (phase=="夜晚" and 10<=local.hour<=14)):
        phase=None
    phase = phase or _estimate_phase(local, season)
    if weather.get("phase_key") in _PHASES:
        logging.getLogger(__name__).info("[photo-phase] time=%s raw=%s selected=%s",
                                         local.strftime("%H:%M"), weather["phase_key"], phase)
    result = {"北京时间": local.strftime("%Y-%m-%d %H:%M"), "季节": season, "时段": phase,
              "依据": source if phase==weather.get("phase") or weather.get("phase")=="晨昏" and phase in ("黎明","黄昏")
                      else source + "，按日期时刻推算时段"}
    if weather.get("sky"):
        result["天气"] = weather["sky"]
    if "temp" in weather:
        result["室外气温"] = f'{weather["temp"]:g}°C'
    return result


def directions(light):
    """Describe physical cues without adding scenery that need not be in frame."""
    phase, sky = light["时段"], light.get("天气", "")
    night = phase in ("夜晚", "晚间")
    if night:
        base = ("室外已入夜，天空深蓝近黑。若有窗，窗外明显暗于屋内，可有零星远灯或玻璃反光。"
                "室内靠现场灯具等局部光源照亮主体，保留暖光和暗部层次。室外用夜间环境光。"
                "晴夜也没有日光、落日余晖或日照光斑。")
    elif phase in ("黄昏", "黎明", "清晨"):
        base = "天空由亮转暗，残余天光低而柔，灯光开始显眼。" if phase == "黄昏" else "天色刚亮，以偏冷的微弱天光为主。"
    else:
        base = "白天以环境天光为主，室内按实际开口采光，不强加窗户。"
        if "晴" in sky and "云" not in sky:
            base += ("冬日太阳较低，受光处有偏长的斜影。" if light["季节"] == "冬季" else
                     "夏季正午光位高，向阳处亮，投影较短。" if light["季节"] == "夏季" and phase == "正午"
                     else "按时刻安排光向，清早和傍晚光线低斜，中午光位较高。")
    if "雪" in sky:
        base += "雪天散射光柔和，若有积雪可反射现场光，雪只出现在室外。"
    elif "雨" in sky:
        base += "雨天压低环境亮度，室外湿面可映出附近光源，无直射阳光。"
    elif "雾" in sky or "霾" in sky or "沙" in sky:
        base += "空气散射降低远处对比度，光源边缘轻柔晕开。"
    elif "阴" in sky or "云" in sky:
        base += "云层柔化环境光，阴影边界柔和，避免大片强烈直射光。"
    if not sky:
        base += "天气未核实，不自行添加降水或特殊天气。"
    return base


def align_draft(prompt, light):
    """Remove conflicting light cues in a current-life draft, keeping actions and props."""
    if not light or not prompt:
        return prompt
    phase = light["时段"]
    if phase in ("夜晚", "晚间"):
        prompt = re.sub(r"(窗外|外面|室外)(?:是|一片|的)?(?:明亮的?|湛蓝的?)?(?:蓝天白云|晴空万里|蓝天|白昼|白天)",
                        r"\1夜色深沉", prompt)
        prompt = re.sub(r"(?:清晨|早晨|上午|中午|午后|下午|傍晚|黄昏|白天)(?=的|时分|[，,。])", "夜晚", prompt)
        prompt = re.sub(r"(?:(?:金色|温暖|灿烂|明媚|耀眼|明亮)的?)?(?:阳光|日光|暖阳|晨光|夕阳|落日|夕照|晚霞|余晖)"
                        r"(?!灯|色|花|房)(?:(?:从窗外|透过窗户?|从窗户?)?(?:直射|斜照|斜射|洒|照|射)进来)?",
                        "现场光线", prompt)
    elif phase in ("黎明", "清晨"):
        prompt = re.sub(r"(?:黄昏|暮色|傍晚|日落|落日|夕阳|落霞|晚霞|残阳|夕照|余晖)(?!路|街|馆|店|广场|大道|色)", "晨光", prompt)
        prompt = re.sub(r"天(?:色|空)由亮转暗|天色渐暗", "天色渐亮", prompt)
    elif phase=="黄昏":
        prompt = re.sub(r"(?:清晨|早晨|破晓|拂晓|黎明|晨曦|晨光|日出|朝霞|朝阳)(?!路|街|馆|店|广场|大道|色)", "暮色", prompt)
    elif phase in ("白天", "正午", "上午", "下午"):
        prompt = re.sub(r"(窗外|室外)(?:已经|已|是)?(?:一片漆黑|夜色深沉|夜幕低垂|繁星点点)", r"\1可见天光", prompt)
        prompt = re.sub(r"(?:深夜|夜晚|夜间|午夜)(?=的|时分|[，,。])", phase, prompt)
    return prompt
