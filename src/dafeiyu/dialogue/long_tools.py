"""Planning estimates only. A tool's own receipt determines its outcome."""
EXPECTED_SECONDS = {"dafeiyu_draw": 30, "dafeiyu_sing": 45, "world_go": 10}


def eligible(name, threshold):
    return name in EXPECTED_SECONDS and threshold >= 0 and EXPECTED_SECONDS[name] > threshold


def interim_wording(value):
    if not isinstance(value, str):
        return ""
    return value.strip()
