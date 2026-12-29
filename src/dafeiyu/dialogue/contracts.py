"""Trusted identities and attributed evidence, independent of AstrBot imports."""
from dataclasses import asdict, dataclass
import math


ACTIVE_KEY = 'dafeiyu_dialogue_v2'


def long_term_filter(actor, origin, platform, group):
    """Use the same source limits before ranking, embedding, or applying row limits."""
    if group:
        local = "(session_id=? AND (user_id=? OR visibility IN ('group','shared','')))"
        args = (origin, actor)
    else:
        # Earlier imports used the private scope key as the session identifier.
        local = "(user_id=? AND session_id IN (?,?) AND visibility<>'group')"
        args = (actor, origin, platform+':private:'+actor)
    public = ("(visibility='public' AND scope_id=? AND "
              "(session_id=?||user_id OR instr(session_id,?)=1))")
    return '('+local+' OR '+public+')', (*args,platform+':public',platform+':FriendMessage:',platform+':GroupMessage:')


@dataclass(frozen=True)
class TurnContext:
    actor: str
    origin: str
    platform: str
    message_id: str
    observed_at: float

    @property
    def is_group(self):return self.origin.startswith(self.platform+':GroupMessage:')

    def __post_init__(self):
        private=self.origin==self.platform+':FriendMessage:'+self.actor
        group=self.origin.startswith(self.platform+':GroupMessage:') and self.origin[len(self.platform+':GroupMessage:'):].isdigit()
        if (not self.actor.isdigit() or not (private or group)
                or isinstance(self.observed_at, bool) or not math.isfinite(self.observed_at)):
            raise ValueError('Invalid conversation identity')


@dataclass(frozen=True)
class MemoryItem:
    id: str
    owner: str
    origin: str
    visibility: str
    kind: str
    text: str
    recorded_at: float
    source: str
    scope_id: str = ''
    occurred_at: float | None = None
    status: str = ''

    def visible_to(self, turn):
        if self.visibility=='public':
            if self.scope_id!=turn.platform+':public':return False
            if self.source=='confirmed_own_publication':return True
            return self.source=='long_term_record' and (
                self.origin==turn.platform+':FriendMessage:'+self.owner
                or self.origin.startswith(turn.platform+':GroupMessage:'))
        if turn.is_group:
            return (self.origin==turn.origin and (self.visibility in ('group','shared','')
                    or self.visibility in ('session','private') and self.owner==turn.actor))
        if self.owner!=turn.actor or self.visibility not in ('session','private','shared',''):return False
        return self.origin==turn.origin or (self.source=='long_term_record'
            and self.origin==turn.platform+':private:'+turn.actor)

    def data(self):
        return asdict(self)


@dataclass(frozen=True)
class CatalogSnapshot:
    items: tuple[MemoryItem, ...]
    unavailable: tuple[str, ...] = ()
    privacy_cutoff: float = 0


@dataclass(frozen=True)
class ActionReceipt:
    action_id: str
    kind: str
    target: str
    status: str
    evidence_id: str = ''

    def supports(self, kind, target):
        return (self.kind == kind and self.target == target and self.status == 'confirmed'
                and bool(self.action_id and self.evidence_id))
