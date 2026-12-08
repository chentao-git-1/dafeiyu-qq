"""The destination, phase and ETA of one native move, scoped to its originating turn."""
from dataclasses import dataclass, replace
import re

from dafeiyu.world.current_activity import FOOTER, HEADER, clock_at
from dafeiyu.world.observation import personal_fields

CLOCK = r'(?:[01]\d|2[0-3]):[0-5]\d'
LEG = re.compile(r'(?:在)?去(?P<place>.+?)的路上(?:（(?P<mode>[^）]+)）)?[，,]\s*(?P<eta>'+CLOCK+r')\s*到')
SCHEDULE = re.compile(r'^好的[。，,]\s*('+CLOCK+r')\s*出发[：:]')
NAME = r'(?P<place>[\w·（）-]{1,36}?)(?=(?:了|啦|呢|呀)?[，,。！？!?；;\s]|(?:了|啦|呢|呀)?$)'
SELF = r'(?:^|(?<=[，,]))[ \t]*(?:我|这会儿|人已经|现在)*'
ETA = re.compile(r'(?P<lead>'+SELF+r'(?:预计|大概|估计|差不多|要|得|会|在)*\s*)(?P<time>'+CLOCK+
                 r')(?P<verb>\s*(?:会|能|左右|大概|预计)?\s*到(?:达)?\s*)'+NAME)
ARRIVAL = re.compile(r'(?:^|(?<=[，,]))\s*(?:我|人|现在|已经|刚刚?|终于)*(?:到了|到达了|到(?=[\w·（）-]{1,36}?[了啦](?:[。！!，,\s]|$)))'+NAME+r'(?:了|啦)?')
HEADING = re.compile(r'(?P<lead>'+SELF+r'(?:已经|正在|还在|在|正)*去)(?P<place>[^，,。！？!?\n]{1,36}?)(?P<tail>的路上)')
LEFT = re.compile(SELF+r'(?:已经|刚刚?|早就)?(?:出发了|动身了|启程了)')
FRAME = re.compile(r'[“「『"？?]|(?:如果|假如|你说|他说|她说|昨天|明天|之前|上一站|下一趟|等到|等我|还没|尚未)')


def location(tool, text, now):
    lines = text.strip().splitlines()
    if not lines:
        return None
    footer = FOOTER.fullmatch(lines[-1])
    if footer:
        stamp = clock_at(footer[1], now)
        if stamp and -5 <= now - stamp.timestamp() <= 95:
            return footer[2].split(' · ', 1)[0]
    if tool == 'world_now' and (header := HEADER.match(lines[0])):
        stamp = clock_at(header[2], now)
        if (stamp and stamp.strftime('%m-%d') == header[1]
                and -5 <= now - stamp.timestamp() <= 95):
            return personal_fields(text).get('你在')
    return None


@dataclass(frozen=True)
class Journey:
    destination: str
    place_id: str
    phase: str
    eta: str
    observed: float

    @classmethod
    def from_move(cls, args, text, now):
        if not args.get('place') or not args.get('by') or not SCHEDULE.match(text):
            return None
        leg = LEG.fullmatch(location('world_go', text, now) or '')
        if not leg or not re.search(re.escape(leg['eta'])+r'\s*到'+re.escape(leg['place'])+r'(?=[。，,！!]|$)', text.splitlines()[0]):
            return None
        return cls(leg['place'], args['place'], leg['mode'] or '', leg['eta'], now)

    def update(self, where, now):
        if where in (self.destination, '在' + self.destination):
            return replace(self, phase='已到达', observed=now)
        leg = LEG.fullmatch(where)
        if leg and leg['place'] == self.destination:
            return replace(self, phase=leg['mode'] or '', eta=leg['eta'], observed=now)
        return None

    def wording(self, draft, now):
        if not 0 <= now - self.observed <= 95:
            return draft
        waiting = self.phase == '准备出发' or self.phase.startswith('等')
        def name(claimed):
            return claimed if self.destination.endswith(claimed) else self.destination

        def check(sentence):
            if FRAME.search(sentence):
                return sentence
            if waiting:
                sentence = LEFT.sub(self.phase, sentence)

            def arrival(match):
                place = name(match['place'])
                if self.phase == '已到达':
                    return match[0].replace(match['place'], place, 1)
                if waiting:
                    return self.phase + '去' + self.destination
                return '在去' + self.destination + '的路上'

            def heading(match):
                if self.phase == '已到达':
                    return '在' + self.destination
                return match['lead'] + name(match['place']) + match['tail']

            sentence = HEADING.sub(heading, sentence)
            sentence = ARRIVAL.sub(arrival, sentence)
            return ETA.sub(lambda m: m['lead'] + self.eta + m['verb'] + name(m['place']), sentence)
        return ''.join(check(s) for s in re.findall(r'[^。！？!?\n]*[。！？!?\n]|[^。！？!?\n]+$', draft))
