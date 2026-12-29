"""Disposable FishWorld receipts. No live account, network or model."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_evening_native
from data.plugins.dafeiyu_dialogue import handovers, living
from dafeiyu.life import friends, personal as p


NOW=datetime(2026,1,1,0,0,9,tzinfo=p.BEIJING).timestamp()
PREVIOUS=NOW-69


class PeerReceipts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.book=p.Journal(Path(temp.name).resolve())
        self.state=dict(key_hash="fixture",binding=dict(umo=p.ORIGIN,sender_id=p.OWNER))
        self.path=self.book.folder/"astrbot_plugin_fishworld/state.json"
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps(self.state),encoding="utf-8")
        self.book.epoch=lambda:4
        self.book.start()
        self.scope=friends.digest(p.ORIGIN,"fixture",p.OWNER,4)

    def packet(self,moments,source="life:sample"):
        return dict(at=NOW,epoch=4,source=source,human="",reply="",auto=True,
                    peer_scope=(self.scope,0),moments=moments)

    def receipts(self):
        with self.book.opened()as db:
            return [dict(r)for r in db.execute("SELECT * FROM peer_receipts ORDER BY kind")]

    async def test_verified_send_at_midnight_uses_one_minute_in_both_stores(self):
        meta=NS(activated=True,star_cls=NS(config={},store=NS(data=self.state)))
        plugin=NS(root=self.book.root,context=NS(get_registered_star=lambda _:meta),
                  personal_book=self.book,personal_tasks=set())
        extra=dict(dafeiyu_generation_contract=True,dafeiyu_context_epoch=4,fishworld_wake_id="wake")
        extra[living.FLOW]={"auto":True}
        event=NS(get_extra=extra.get,set_extra=extra.__setitem__,unified_msg_origin=p.ORIGIN,
                 message_obj=NS(message_id="sample"),get_sender_id=lambda:p.OWNER,is_private_chat=lambda:True)
        tool=NS(name="world_say",mcp_server_name="fish-world")
        args=dict(fish="#21",text="别把这句话存到回执里",invite=True)
        raw="已说出，青檬现在就能听到。\n你邀请她跟你结伴出去逛：她答应了，你去哪她跟着去。\n—— 现在 23:59 · 在图书馆"
        with patch.object(handovers.time,"time",return_value=NOW):
            await handovers.begin(plugin,event,{})
            living.prepare(plugin,event,NS(system_prompt=""),{})
            living.observe(event,tool,args,raw,True)
            living.observe(event,NS(name="world_say",mcp_server_name="other"),args,raw,False)
            self.assertEqual(extra[living.TURN]["moments"],[])
            for _ in range(2):
                living.observe(event,tool,args,raw,False)
                await handovers.observe(plugin,event,tool,args,raw)
            living.finish(plugin,event,True,"")
            await asyncio.gather(*plugin.personal_tasks)
        rows=self.receipts()
        self.assertEqual([r["kind"] for r in rows],["peer","peer_crew","peer_invite"])
        self.assertEqual(len({r["receipt"] for r in rows}),1)
        self.assertNotIn(args["text"],json.dumps(rows,ensure_ascii=False))
        self.assertEqual({(r["scope"],r["peer"],r["name"],r["at"],r["recorded_at"],r["clock"])for r in rows},
                         {(self.scope,friends.peer_key("21"),"青檬",PREVIOUS,NOW,"city")})
        native=friends.attributed(self.book.root/handovers.FILE,self.scope,p.OWNER,p.ORIGIN,0,NOW)
        self.assertEqual({r[2] for r in native},{PREVIOUS})
        self.assertEqual(len(self.book.data["moments"]),1)
        self.book.forget("forget_selected",[rows[0]["source"]])
        self.assertEqual(self.receipts(),[])

    def test_identity_clock_and_direction(self):
        say=lambda who,text,**opts:p.facts_from_world("world_say",dict(fish=who,**opts),text,NOW)
        for raw in ("[E_LIMIT] 已说出。","> 已说出，青檬现在就能听到。","已说出，其他现在就能听到。"):
            self.assertFalse(say("青檬#21",raw))
        self.assertFalse(say("#21","你把花送给了青檬#22。",give="花"))
        self.assertFalse(say("#21","已说出，大家都听见了。",**{"with":"crew"}))
        unnamed=say("#21","消息已送到。")
        legacy=say("青檬","已说出，青檬现在就能听到。")
        self.assertNotIn("peer_key",legacy[0])
        self.assertEqual(unnamed[0]["label"],"")
        note=say("#22","已给青檬留言。")
        gift=say("#22","你把花送给了青檬#22。",give="花")
        turn=self.packet(unnamed+legacy+note+gift)
        self.assertTrue(self.book.commit(turn))
        self.assertFalse(self.book.commit(turn))
        rows=self.receipts()
        self.assertEqual({(r["peer"],r["channel"])for r in rows},
                         {(friends.peer_key("21"),"消息"),(friends.peer_key("22"),"留言"),(friends.peer_key("22"),"赠礼")})
        self.assertTrue(all(r["at"]==NOW and r["clock"]=="local" and r["own"]==1 for r in rows))
        self.book.forget("forget_all",[])
        self.assertEqual(self.receipts(),[])

    def test_roster_cutoff_and_binding(self):
        rows=p.facts_from_world("world_now",{},"12-31 周三 23:59 · 晴\n你在：书店\n同行：青檬#21\n> 同行：别鱼#90",NOW)
        self.assertEqual([r["at"]for r in rows if r.get("peer_key")],[PREVIOUS])
        self.book.commit(dict(self.packet(rows),peer_scope=(self.scope,PREVIOUS+1)))
        self.assertEqual(self.receipts(),[])
        self.path.write_text(json.dumps(dict(self.state,key_hash="changed")),encoding="utf-8")
        self.book.commit(self.packet(rows,"life:next"))
        self.assertEqual(self.receipts(),[])


if __name__=="__main__":unittest.main(argv=["peer_receipts"])
