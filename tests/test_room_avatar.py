"""A disposable private room, with no account access, provider call or outgoing message."""
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import time
import unittest
from unittest.mock import patch

import test_evening_native
from PIL import Image
from data.plugins.dafeiyu_dialogue import handovers, living
from dafeiyu.initiative import stickers
from dafeiyu.life import friends, personal, avatar


class Portrait(unittest.TestCase):
    def test_scoped_choice(self):
        with tempfile.TemporaryDirectory()as directory:
            book=personal.Journal(Path(directory).resolve())
            book.epoch=lambda:3
            world=book.folder/'astrbot_plugin_fishworld/state.json'
            world.parent.mkdir(parents=True)
            owner=personal.OWNER
            world.write_text(json.dumps(dict(key_hash='sample',binding=dict(umo=personal.ORIGIN,sender_id=owner))))
            media=book.folder/'meme_manager'
            pack=media/'packs'/stickers.PACK
            (pack/'memes/test').mkdir(parents=True)
            images={f'memes/test/tinglan_{i:03}.png':{'title':t}for t,i in avatar.SLOTS.items()}
            (media/'keyword_catalog.json').write_text(json.dumps({'images':images}))
            with BytesIO() as image:
                Image.new('RGB', (320, 320), 'teal').save(image, format='PNG')
                png=image.getvalue()
            for title in ('等鱼','递可可','犯困'):
                (pack/f'memes/test/tinglan_{avatar.SLOTS[title]:03}.png').write_bytes(png)
            book.start()
            self.assertEqual(len(book.avatar_assets),96)
            self.assertNotIn('title',book.data['avatar'])
            scope=(friends.digest(personal.ORIGIN,'sample',owner,3),0)
            plugin=NS(personal_book=book,context=NS(get_registered_star=lambda _:None))
            stamp=time.time()-120
            def turn(i,value=None,bad=False):
                event=test_evening_native.event('',uid=owner,mid='fishworld_'+str(i))
                for name,data in [('fishworld_wake_id','wake'),('dafeiyu_generation_contract',True),
                    ('dafeiyu_context_epoch',3),(living.FLOW,dict(auto=True,facts={
                        '你在':'海边','photo_weather':{'sky':'晴','temp':16},'穿着':'薄毛衣'})),
                    ('dafeiyu_self_mood_turn',{'offered_view':{'tone':'放松'}}),
                    (stickers.READY,True)]:event.set_extra(name,data)
                req=NS(system_prompt=stickers.HINT)
                with patch.object(handovers,'receipt_scope',return_value=scope),patch.object(
                        living,'background',side_effect=lambda _,fn,*a:fn(*a)):
                    living.prepare(plugin,event,req,{'text':''})
                    ctx=event.get_extra(living.TURN)
                    self.assertTrue(ctx['avatar_offered'])
                    self.assertEqual(req.system_prompt.count(stickers.MENU),1)
                    for detail in ('薄毛衣','放松','晴','手记头像'):self.assertIn(detail,req.system_prompt)
                    ctx['at']=stamp+i
                    obj=dict(life={'avatar':value})if value is not None else {'meme':'犯困'}
                    living.propose(event,obj,bad)
                    living.finish(plugin,event,True,'')
                    event.send.assert_not_called()
            turn(1,'等鱼')
            self.assertEqual(book.data['avatar']['title'],'等鱼')
            turn(5,'递可可')
            turn(3,'等鱼')
            turn(6)
            turn(7,'../home.png')
            turn(8,'犯困',True)
            book.reload()
            self.assertEqual(book.data['avatar']['title'],'递可可')
            with book.opened()as db:
                self.assertEqual(db.execute('select count(*) from room_avatars').fetchone()[0],2)
            book.forget('forget_all',[])
            self.assertNotIn('title',book.data['avatar'])


if __name__=='__main__':unittest.main()
