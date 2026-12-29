"""Request-local context packing for owned dialogue; preserves whole rounds without LLM calls."""
import json
from astrbot.core.agent.context.round_utils import split_into_rounds
from astrbot.core.agent.context.token_counter import EstimateTokenCounter


class LocalContext:
    def __init__(self,runner):
        self.runner=runner;self.counter=EstimateTokenCounter()
        self.local_only=True;self.dropped_rounds=0

    async def process(self,messages,trusted_token_usage=0):
        # A previous API usage count includes tools and a different prompt; it is
        # not the current messages' size, especially after trimming or a tool step.
        provider=self.runner.provider
        window=int(provider.provider_config.get('max_context_tokens') or 16384)
        config=getattr(self.runner,'request_context_manager_config',None)
        if getattr(config,'max_context_tokens',0)>0:
            window=min(window,config.max_context_tokens)
        tools=getattr(self.runner.req.func_tool,'tools',[]) or []
        schema=json.dumps([dict(name=t.name,description=t.description,parameters=t.parameters) for t in tools],ensure_ascii=False,default=str)
        overhead=self.counter._estimate_tokens(schema)
        ceiling=max(2000,window-overhead-1600)
        system=[m for m in messages if m.role=='system']
        rounds=split_into_rounds([m for m in messages if m.role!='system'])
        kept=list(rounds)
        while len(kept)>1 and self.counter.count_tokens([*system,*[m for r in kept for m in r]])>ceiling:
            kept.pop(0);self.dropped_rounds+=1
        return [*system,*[m for r in kept for m in r]]
