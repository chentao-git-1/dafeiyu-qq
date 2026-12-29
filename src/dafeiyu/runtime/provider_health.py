"""Keep transport health per configured provider, without logging addresses or prompts."""
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
import logging
import time
from urllib.parse import urlsplit

LOG=logging.getLogger(__name__)


def source(provider):
    cfg=getattr(provider,"provider_config",None) or {}
    if not isinstance(cfg,dict):return ""
    # Only a digest of the serving endpoint, never keys, labels or URL parameters.
    try:host=urlsplit(str(cfg.get("api_base") or "")).hostname
    except ValueError:host=None
    value=host or cfg.get("provider_source_id") or cfg.get("id")
    return sha256(str(value).encode()).hexdigest()[:12] if value else ""


def temporary(error):
    for _ in range(4):
        if not isinstance(error,Exception):break
        resp=getattr(error,"response",None)
        status=getattr(error,"status_code",None) or getattr(resp,"status_code",None)
        detail=str(error).lower()
        if any(key in detail for key in ("moderation","content_policy","content_filter","data_inspection","内容安全")):
            break
        if status in (502,503,504,408) or any(k in detail for k in (
                "database_unavailable","benefit_grants_unavailable","service_unavailable")):
            wait=(getattr(resp,"headers",{}) or {}).get("retry-after","")
            return "upstream_"+str(status or 503),int(wait) if str(wait).isdigit() and len(str(wait))<6 else 0
        if isinstance(error,(TimeoutError,ConnectionError)) or type(error).__name__ in ("APITimeoutError","APIConnectionError"):
            return "timeout" if "imeout" in type(error).__name__ else "connection",0
        attempt=getattr(error,"last_attempt",None)
        error=attempt.exception() if attempt and attempt.done() and not attempt.cancelled() else error.__cause__
    return "",0


@dataclass
class Record:
    failures:list=field(default_factory=list)
    until:float=0.
    healthy:float=0.
    counts:Counter=field(default_factory=Counter)


class Routes:
    def __init__(self,clock=time.monotonic):
        self.clock=clock
        self.state={}
        self.city_samples={}

    @staticmethod
    def _city_key(provider):
        config=getattr(provider,'provider_config',{}) or {}
        return (source(provider),str(config.get('id',''))) if isinstance(config,dict) and source(provider) else None

    def city_result(self,provider,seconds,success):
        """Observe natural city inferences only. Never probe with extra requests."""
        key=self._city_key(provider)
        if not key or seconds<0:return
        now=self.clock()
        recent=[p for p in self.city_samples.get(key,()) if 0<=now-p[0]<=3600]
        self.city_samples[key]=[*recent,(now,seconds,success)][-16:]

    def city_backups(self,primary,ordered):
        # Leave the normal first choice (including existing health failover)
        # alone. Only compare proven, compatible session backups.
        if len(ordered)<3:return ordered
        cfg=getattr(primary,'provider_config',{}) or {}
        now=self.clock()
        eligible=[]
        for index,p in enumerate(ordered[1:],1):
            other=getattr(p,'provider_config',{}) or {}
            if (self.avoid(p) or not set(cfg.get('modalities') or ())<=set(other.get('modalities') or ())
                    or (other.get('max_context_tokens') or 0)<(cfg.get('max_context_tokens') or 0)):
                continue
            samples=[s for s in self.city_samples.get(self._city_key(p),()) if 0<=now-s[0]<=3600]
            if not samples:continue
            elapsed=sorted(s[1] for s in samples if s[2])
            # A transient failure can deprioritize a provider immediately. Two
            # successful calls are needed before ranking by observed speed.
            score=(not samples[-1][2],1-len(elapsed)/len(samples),
                   elapsed[len(elapsed)//2] if len(elapsed)>=2 else float('inf'))
            eligible.append((index,score,p))
        result=list(ordered)
        for (index,_,_),(_,_,p) in zip(eligible,sorted(eligible,key=lambda row:row[1])):
            result[index]=p
        return result

    def failure(self,provider,error,lane):
        reason,wait=temporary(error)
        key=source(provider)
        if not reason or not key:return
        now=self.clock()
        row=self.state.setdefault(key,Record())
        row.failures=[x for x in row.failures if 0<=now-x<=180]+[now]
        row.counts[reason]+=1
        if len(row.failures)>=2 or wait:
            # Preference only. An unavailable alternative still leaves the configured route usable.
            row.until=max(row.until,now+max(wait, min(120,30*max(1,len(row.failures)-1))))
        LOG.info("[provider-route] source=%s lane=%s result=%s recent=%d prefer_other=%s",
                 key,lane,reason,len(row.failures),row.until>now)

    def success(self,provider,lane,*,switched=False):
        key=source(provider)
        if not key:return
        row=self.state.setdefault(key,Record())
        row.healthy=self.clock()
        recovered=bool(row.until)
        row.until=0.
        row.failures.clear()
        row.counts["ok"]+=1
        if switched or recovered:
            row.counts["switched" if switched else "recovered"]+=1
            LOG.info("[provider-route] source=%s lane=%s result=%s",key,lane,
                     "fallback_model_ok" if switched else "recovered")

    def avoid(self,provider):
        row=self.state.get(source(provider))
        return bool(row and row.until>self.clock())

    def order(self,primary,alternates,*,explicit=False):
        pool=[primary]
        for obj in alternates:
            if obj is not None and all(old is not obj for old in pool):pool.append(obj)
        if len(pool)<2:return pool
        cfg=getattr(primary,"provider_config",{}) or {}
        def equivalent(alt):
            other=getattr(alt,"provider_config",{}) or {}
            return (not explicit and source(alt) and set(cfg.get("modalities")or())<=set(other.get("modalities")or())
                    and (not cfg.get("max_context_tokens") or
                         (other.get("max_context_tokens") or 0)>=cfg["max_context_tokens"]))
        # Each new OpenDesign request starts on the configured primary.
        # A previous background timeout must not promote the paid backup.
        from .model_routes import PRIMARY
        if cfg.get('id') != PRIMARY and self.avoid(primary):
            ok=[obj for obj in pool[1:] if equivalent(obj) and not self.avoid(obj)]
            if ok:
                # Prefer a route with an actual successful call. Unknown routes retain configured order.
                best=max(ok,key=lambda obj:bool(getattr(self.state.get(source(obj)),"healthy",0)))
                pool.remove(best)
                pool.insert(0,best)
        return [pool[0],*sorted(pool[1:],key=self.avoid)]


routes=Routes()
