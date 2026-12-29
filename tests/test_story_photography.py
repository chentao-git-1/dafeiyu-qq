"""Role photographs retain provenance, delivery scope and continuity; mock image/text providers only."""
import asyncio
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock,patch
from PIL import Image as PillowImage
from mcp.types import CallToolResult, TextContent, Tool

import test_nightly_agenda as agenda
from dafeiyu.media.drawing.works import WorkHistory
from dafeiyu.media.drawing.framing import image_facts,image_prompt
from dafeiyu.media.drawing import framing
from dafeiyu.dialogue.growth import own_experiences
from dafeiyu.dialogue.self_state import self_state
from dafeiyu.life.planning import parse_choice
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.message.components import Image
from data.plugins.astrbot_plugin_dafeiyu_draw import main as adapter
from data.plugins.astrbot_plugin_dafeiyu_draw.photo_reference import FACE_SHEET, FILM_STYLE, VIEWS, photo_input
from data.plugins.astrbot_plugin_fishworld.main import FishWorldPlugin
from data.plugins.astrbot_plugin_qzone.core.editorial import EditorialPolicy
from data.plugins.astrbot_plugin_qzone.core.post_images import prepare_post_images
f=agenda.base.fixture


class PhotoHistory(unittest.TestCase):
    def test_optional_reference_keeps_the_requested_outfit_in_both_modes(self):
        scene = '窗边的姜黄毛衣'
        with patch.object(framing, 'STORY_REFERENCE', None):
            prompt = image_prompt(scene, 'story_photo')
            self.assertIn('二维动画插画', prompt)
            self.assertIn(scene, prompt)
            self.assertNotIn('参考图', prompt)
        with patch.object(framing, 'STORY_REFERENCE', Path('fixture-reference.jpg')):
            prompt = image_prompt(scene, 'story_photo')
            self.assertIn('参考图', prompt)
            self.assertIn(scene, prompt)

    def test_legacy_read_is_read_only_and_migration_preserves_old_artwork(self):
        with tempfile.TemporaryDirectory() as tmp:
            images=Path(tmp)/'images';images.mkdir();old=images/'drawing-old.png';old.write_bytes(b'old artifact')
            path=images.parent/'works.db';sha=hashlib.sha256(old.read_bytes()).hexdigest()
            with closing(sqlite3.connect(path)) as db,db:
                db.execute('CREATE TABLE works(id TEXT PRIMARY KEY,actor TEXT,origin TEXT,artifact TEXT,sha TEXT,description TEXT,completed REAL)')
                db.execute('INSERT INTO works VALUES(?,?,?,?,?,?,?)',('old',f.OWNER,f.ORIGIN,old.name,sha,'旧画作',1000))
            store=WorkHistory(images,clock=lambda:1100);before=path.read_bytes()
            self.assertEqual(store.recent(f.OWNER,f.ORIGIN)[0]['presentation'],'artwork');self.assertEqual(path.read_bytes(),before)
            epoch=store.begin(f.OWNER,f.ORIGIN);new=images/'drawing-new.png';new.write_bytes(b'new artifact')
            ident=store.record(f.OWNER,f.ORIGIN,new,'南桥的街灯',epoch,'story_photo')
            reopened=WorkHistory(images,clock=lambda:1100);rows=reopened.recent(f.OWNER,f.ORIGIN)
            photo=next(r for r in rows if r['id']==ident)
            self.assertEqual(photo['presentation'],'story_photo');self.assertEqual(photo['production'],'generated_image')
            self.assertFalse(photo['physical_camera_used']);self.assertEqual(photo['delivery'],'sent')
            self.assertEqual(next(r for r in rows if r['id']=='old')['presentation'],'artwork')
            self.assertFalse(reopened.recent(f.FRIEND,f.ORIGIN))
            self.assertEqual(reopened.forget(f.OWNER,f.ORIGIN),2)
            self.assertIsNone(reopened.record(f.OWNER,f.ORIGIN,new,'已遗忘的在途照片',epoch,'story_photo'))

    def test_explicit_artwork_is_not_rewritten_and_invalid_modes_are_rejected(self):
        self.assertEqual(image_prompt('一个图表','artwork'),'一个图表')
        self.assertNotIn('临湾', image_prompt('镜头朝外的街角', 'story_photo'))
        self.assertIn('临湾的旧街角', image_prompt('回忆临湾的旧街角', 'story_photo'))
        with self.assertRaises(ValueError):image_facts('real_camera')
        with tempfile.TemporaryDirectory() as tmp:
            store=agenda.LifeStore(Path(tmp));packet=agenda.materials(store,agenda.SelfJournal(store.root),'2026-11-07',9,21,'2.00',now=agenda.stamp())
            value=agenda.choice(kind='reading',presentation='story_photo')
            with self.assertRaises(ValueError):parse_choice(json.dumps(value),packet)

    def test_face_reference_follows_who_is_in_this_picture(self):
        with tempfile.TemporaryDirectory() as tmp:
            sheet=Path(tmp)/FACE_SHEET
            PillowImage.new('RGB',(12,12),'blue').save(sheet)
            for brief in ('陈听澜的侧脸，神情平静，穿深绿外套','听澜和思思在窗边合影'):
                prompt,ref=photo_input(brief,'story_photo',sheet)
                self.assertIsNone(ref)
                self.assertIn(brief,prompt)
                self.assertIn('蓝紫色长发的女孩',prompt)
            for brief in ('思思的自拍','听澜拍下的溪水和石头','只拍背影，不露脸',
                          '上张是听澜的自拍\n本轮完整画面描述：湖面和小船',
                          '动态文案：我的自拍\n爸爸指定的画面要求：一束玫瑰'):
                self.assertIsNone(photo_input(brief,'story_photo',sheet)[1])
            self.assertIsNone(photo_input('自拍，只露手','story_photo',sheet,shows_face=False,portrait=True)[1])
            self.assertIsNone(photo_input('平静地望向窗外','story_photo',sheet,portrait=True)[1])
            self.assertEqual(photo_input('一张风力分布图','artwork',sheet),('一张风力分布图',None))
            prompt,ref=photo_input('听澜的头像，用木刻版画风格','artwork',sheet)
            self.assertEqual(ref,sheet)
            self.assertIn('木刻版画',prompt)
            self.assertNotIn('二维手绘',prompt)


class PhotoTool(unittest.IsolatedAsyncioTestCase):
    def drawing(self,root):
        draw=adapter.DafeiyuDraw.__new__(adapter.DafeiyuDraw)
        draw.config={'enabled':True,'api_key':'synthetic','cooldown_seconds':0};draw.lock=asyncio.Lock();draw.last={}
        draw.image_dir=root/'images';draw.image_dir.mkdir();draw.works=WorkHistory(draw.image_dir)
        draw._allowed=lambda event:True;draw._prune=lambda:None;draw.intent_context=adapter.IntentContext()
        draw.context=NS(get_config=lambda *args:{'platform_settings':{}})
        return draw

    async def test_plain_requests_copied_into_pose_still_vary_the_shot(self):
        scene = "听澜骑车，左侧是海，右侧是商铺。"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draw = self.drawing(root)
            sheet = root / 'references' / FACE_SHEET
            sheet.parent.mkdir()
            PillowImage.new('RGB', (12, 12), 'blue').save(sheet)
            with patch.object(adapter, 'generate', AsyncMock(return_value=(b'fixture','.png',(18,18)))) as generate:
                last = None
                for human in ("没事\n看看你", "看看你", "我看看你"):
                    await draw.draw_tool(f.event(human),scene,'story_photo',shows_face=True,requested_pose=human)
                    args = generate.await_args
                    self.assertEqual(args.kwargs['reference'],sheet)
                    self.assertNotIn("依照对方指定的拍法",args.args[1])
                    chosen = next(v for v in VIEWS if v in args.args[1])
                    self.assertNotEqual(last,chosen)
                    last = chosen
                await draw.draw_tool(f.event("看看你，举起左手"),scene,'story_photo',shows_face=True,requested_pose="举起左手")
                self.assertIn("依照对方指定的拍法：举起左手",generate.await_args.args[1])
                self.assertNotIn("自然可行时的机位建议",generate.await_args.args[1])

    async def test_private_bedside_photo_with_visible_face_uses_uploaded_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draw = self.drawing(root)
            sheet = root / 'references' / FACE_SHEET
            sheet.parent.mkdir()
            PillowImage.new('RGB', (12, 12), 'blue').save(sheet)
            scene = '听澜侧躺在枕头上，穿格子睡衣，脸颊被枕头压红了。'
            with patch.object(adapter, 'generate', AsyncMock(return_value=(b'fixture', '.png', (18, 18)))) as generate:
                await draw.draw_tool(f.event('拍个照看看'), scene, 'story_photo', shows_face=True)
                self.assertEqual(generate.await_args.kwargs['reference'], sheet)
                self.assertIn('格子睡衣', generate.await_args.args[1])
                await draw.draw_tool(f.event('只拍床头灯'), '床头一盏灯', 'story_photo', shows_face=False)
                self.assertIsNone(generate.await_args.kwargs['reference'])

    async def test_private_reference_respects_opt_out_camera_subject_and_group_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draw = self.drawing(root)
            sheet = root / 'references' / FACE_SHEET
            sheet.parent.mkdir()
            PillowImage.new('RGB', (12, 12), 'blue').save(sheet)
            shots = [
                ('拍个照，这次别用参考图', '听澜的侧脸', True, '', None),
                ('拍个照', '思思的自拍', None, '', None),
                ('拍个照', '听澜的背影，思思面对镜头', None, '', None),
                ('拍个照', '听澜的背影，思思面对镜头', True, '', None),
                ('只拍风景', '空镜头，湖面倒映山色', True, '', None),
                ('拍个照', '听澜的背影，镜中映出听澜的侧脸', None, '', sheet),
                ('拍个照', '听澜和思思的合影', True, '', sheet),
                ('拍个照', '听澜的侧脸', True, 'example-group', None),
            ]
            with patch.object(adapter, 'generate', AsyncMock(return_value=(b'fixture', '.png', (18, 18)))) as generate:
                for request, scene, visible, group, expected in shots:
                    with self.subTest(request=request, scene=scene, group=group):
                        event = f.event(request)
                        with patch.object(event, 'get_group_id', return_value=group):
                            await draw.draw_tool(event, scene, 'story_photo', shows_face=visible)
                        self.assertEqual(generate.await_args.kwargs['reference'], expected)

    async def test_life_snapshot_follows_action_unless_the_user_directs_the_shot(self):
        scene = '听澜坐在书桌前看书，手压着书页，抬头看镜头笑。'
        with tempfile.TemporaryDirectory() as tmp:
            draw = self.drawing(Path(tmp))
            sheet = Path(tmp) / 'references' / FACE_SHEET
            sheet.parent.mkdir()
            PillowImage.new('RGB', (12, 12), 'blue').save(sheet)
            with patch.object(adapter, 'generate', AsyncMock(return_value=(b'fixture', '.png', (18, 18)))) as generate:
                for message, quote in [('没事的，让我看看', ''), ('给我一张自拍', '歪头看镜头笑')]:
                    await draw.draw_tool(f.event(message), scene, 'story_photo', shows_face=True, requested_pose=quote)
                    self.assertIn('抓住她正在做这件事的瞬间', generate.await_args.args[1])
                    self.assertNotIn('抬头看镜头笑', generate.await_args.args[1])
                    self.assertNotIn('依照对方指定的拍法', generate.await_args.args[1])
                    self.assertEqual(generate.await_args.kwargs['reference'], sheet)
                await draw.draw_tool(f.event('这次请歪头看镜头笑'), scene, 'story_photo',
                                     shows_face=True, requested_pose='歪头看镜头笑')
                self.assertTrue(generate.await_args.args[1].endswith('依照对方指定的拍法：这次请歪头看镜头笑'))
                for quote in ('看镜头笑', ''):
                    await draw.draw_tool(f.event('别再看镜头笑，继续读书'), scene, 'story_photo',
                                         shows_face=True, requested_pose=quote)
                    self.assertTrue(generate.await_args.args[1].endswith('依照对方指定的拍法：别再看镜头笑'))
                    self.assertNotIn('抬头看镜头笑', generate.await_args.args[1])
                for presentation, face in [('artwork', True), ('story_photo', False)]:
                    await draw.draw_tool(f.event('画张图'), '院子里的石头', presentation, shows_face=face)
                    self.assertNotIn('本张取景', generate.await_args.args[1])
                self.assertEqual(generate.await_count, 7)

    async def test_bus_snapshot_preserves_the_scene_without_inheriting_a_face_angle(self):
        scene = ('真实感自拍，午间公交车上。蓝色长发的女孩听澜坐在37路车窗边，穿着砖红色粗针毛衣配米色阔腿裤，'
                 '側身举着手机自拍，另一只手扶着车窗边，窗外是灰阴的天空和掠过的街景行道树，'
                 '车厢里光线柔和，她表情放松地看镜头。')
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            draw = self.drawing(base)
            refs = base / 'references'
            (refs / 'views').mkdir(parents=True)
            for path in [refs / FACE_SHEET, refs / 'views' / 'profile.jpg']:
                PillowImage.new('RGB', (12, 12), 'blue').save(path)
            with patch.object(adapter, 'generate', AsyncMock(return_value=(b'fixture', '.png', (18, 18)))) as generate:
                selected = []
                for request in ('哦哦，让我看看你那边', '给我看看你，不用我给的脸部参考图'):
                    await draw.draw_tool(f.event(request), scene, 'story_photo', shows_face=True)
                    prompt = generate.await_args.args[1]
                    self.assertEqual(generate.await_args.kwargs['reference'], None if '不用' in request else refs / FACE_SHEET)
                    for part in ('37路', '砖红色', '阔腿裤', '放在大腿上', '行道树', '表情放松', '脚底着地', '手掌和手指完整入画'):
                        self.assertIn(part, prompt)
                    for part in ('举着手机自拍', '看镜头', '参考侧颜', '真实感自拍', '扶着车窗边'):
                        self.assertNotIn(part, prompt)
                    selected.append(next(view for view in VIEWS if view in prompt))
                self.assertNotEqual(*selected)
                for pose in ('向左回头', '朝右看', '正面看镜头'):
                    await draw.draw_tool(f.event(pose), scene, 'story_photo', shows_face=True, requested_pose=pose)
                    self.assertEqual(generate.await_args.kwargs['reference'], refs / FACE_SHEET)
                    self.assertTrue(generate.await_args.args[1].endswith(pose))
                    self.assertFalse(any(view in generate.await_args.args[1] for view in VIEWS))
                await draw.draw_tool(f.event('给我一张自拍'), scene, 'story_photo', shows_face=True)
                self.assertIn('手机在取景框外', generate.await_args.args[1])

    def test_seated_snapshot_only_relaxes_an_incidental_hand_after_a_discarded_selfie(self):
        scene = '听澜坐在37路车窗边，側身举着手机自拍，另一只手扶着车窗边，窗外有树。'
        sheet = Path('unused-face-sheet.jpg')
        cases = [
            (scene, '看看你那边', '松松放在大腿上'),
            (scene, '手扶着车窗边看风景', '一只手扶着车窗边'),
            (scene, '给我一张自拍', '一只手扶着车窗边'),
            (scene.replace('坐在', '站在'), '看看你那边', '一只手扶着车窗边'),
            (scene.replace('扶着车窗边', '翻书'), '看看你那边', '一只手翻书'),
            (scene.replace('扶着车窗边', '推开车窗'), '看看你那边', '一只手推开车窗'),
            (scene.replace('側身举着手机自拍，', ''), '看看你那边', '扶着车窗边'),
        ]
        for draft, request, expected in cases:
            with self.subTest(draft=draft, request=request):
                prompt, ref = photo_input(draft, 'story_photo', sheet, shows_face=True, chat_request=request)
                self.assertIn(expected, prompt)
                if '松松放在大腿上' != expected:
                    self.assertNotIn('松松放在大腿上', prompt)
                self.assertIsNone(ref)
        for draft in (scene.replace('坐在', '站在'), scene.replace('坐在', '抱膝坐在')):
            prompt, _ = photo_input(draft, 'story_photo', sheet, shows_face=True, chat_request='看看你')
            self.assertNotIn('脚底着地', prompt)
            self.assertNotIn('取景下沿在鞋底以下', prompt)
        close, _ = photo_input(scene, 'story_photo', sheet, shows_face=True, chat_request='只拍上半身')
        self.assertNotIn('取景下沿在鞋底以下', close)

    async def test_private_and_qzone_select_one_reference_and_send_only_the_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); draw=self.drawing(root)
            directory=root/'references';directory.mkdir()
            sheet=directory/FACE_SHEET
            PillowImage.new('RGB',(12,12),'blue').save(sheet)
            buf=io.BytesIO()
            PillowImage.new('RGB',(18,18),'green').save(buf,format='PNG')
            rendered=buf.getvalue()
            event=f.event('想看看你，按脸部参考图画')
            covers=NS(get_registered_star=lambda _:NS(activated=True,star_cls=draw))
            with patch.object(adapter,'generate',AsyncMock(return_value=(rendered,'.png',(18,18)))) as generate:
                result=await draw.draw_tool(event,'平静地朝镜头看','story_photo',shows_face=True)
                self.assertEqual(json.loads(result)['delivery'],'sent')
                self.assertEqual(generate.await_args.kwargs['reference'],sheet)
                event.send.assert_awaited_once()
                self.assertEqual(next(draw.image_dir.glob('drawing-*.png')).read_bytes(),rendered)
                paths=await prepare_post_images(covers,'桥边留念',image_prompt='转头微笑',shows_face=True,
                                                owner_direction='按脸部参考图画，转头微笑')
                self.assertEqual(generate.await_args.kwargs['reference'],sheet)
                self.assertNotEqual(Path(paths[0]).read_bytes(),sheet.read_bytes())
                await prepare_post_images(covers,'我的自拍',image_prompt='只拍溪水',shows_face=False)
                self.assertIsNone(generate.await_args.kwargs['reference'])
                self.assertEqual(generate.await_count,3)

    async def test_photo_is_sent_once_and_its_meaning_survives_a_later_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            draw=self.drawing(Path(tmp));event=f.event('拍一张你的房间')
            with patch.object(adapter,'generate',AsyncMock(return_value=(b'synthetic photo','.png',(1024,1024)))) as generate:
                result=json.loads(await draw.draw_tool(event,'从窗边看向临湾的街道'))
            generate.assert_awaited_once();event.send.assert_awaited_once()
            self.assertIn('从窗边看向临湾的街道', generate.await_args.args[1])
            self.assertIsNone(generate.await_args.kwargs['reference'])
            self.assertNotIn('蓝紫色长发的女孩', generate.await_args.args[1])
            self.assertIn(FILM_STYLE,generate.await_args.args[1])
            self.assertEqual(result['presentation'],'story_photo');self.assertEqual(result['delivery'],'sent')
            self.assertTrue(result['generated']);self.assertFalse(result['physical_camera_used'])
            rows=draw.conversation_works(f.OWNER,f.ORIGIN)
            self.assertEqual(rows[0]['content_nature'],'fictional_photo')
            self.assertTrue(rows[0]['description_is_generation_request_not_visual_inspection'])
            self.assertFalse(draw.conversation_works(f.FRIEND,f.ORIGIN))
            self.assertFalse(any(isinstance(p,adapter.Plain) for p in event.send.await_args.args[0].chain))

    async def test_artwork_continuation_inherits_mode_and_explicit_photo_can_change_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            draw=self.drawing(Path(tmp))
            with patch.object(adapter,'generate',AsyncMock(return_value=(b'synthetic work','.png',(1024,1024)))) as generate:
                first=json.loads(await draw.draw_tool(f.event('画个城市标志'),'临湾的标志设计','artwork'))
                second=json.loads(await draw.draw_tool(f.event('换成蓝色'),'把临湾标志换成蓝色'))
                third=json.loads(await draw.draw_tool(f.event('换成照片'),'拍下门口挂着的临湾标志','story_photo'))
            self.assertEqual([first['presentation'],second['presentation'],third['presentation']],['artwork','artwork','story_photo'])
            self.assertEqual(generate.await_count,3)
            self.assertNotIn(FILM_STYLE,generate.await_args_list[1].args[1])
            self.assertIn(FILM_STYLE,generate.await_args_list[2].args[1])

    async def test_unconfirmed_send_does_not_create_a_delivered_photo_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            draw=self.drawing(Path(tmp));event=f.event('拍张照片');event.send=AsyncMock(side_effect=TimeoutError())
            with patch.object(adapter,'generate',AsyncMock(return_value=(b'synthetic photo','.png',(1024,1024)))) as generate:
                result=await draw.draw_tool(event,'临湾的街道','story_photo')
            self.assertIn('发送未确认',result);self.assertFalse(draw.conversation_works(f.OWNER,f.ORIGIN))
            self.assertIsNone(event.get_extra('dafeiyu_image_result',None));generate.assert_awaited_once()


class WorldDiaryCover(unittest.IsolatedAsyncioTestCase):
    def assert_life_portrait(self, call):
        self.assertEqual(call.kwargs['reference'], self.sheet)

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.editorial = EditorialPolicy(root / 'posts.db')
        self.draw = PhotoTool.drawing(self, root)
        self.context = NS(get_registered_star=lambda _: NS(activated=True, star_cls=self.draw))
        self.sheet = root / 'references' / FACE_SHEET
        self.sheet.parent.mkdir()
        PillowImage.new('RGB', (12, 12), 'blue').save(self.sheet)
        output = io.BytesIO()
        PillowImage.new('RGB', (18, 18), 'green').save(output, format='PNG')
        transport = patch.object(adapter, 'generate', new=AsyncMock(
            return_value=(output.getvalue(), '.png', (18, 18))))
        self.generate = transport.start()
        self.addCleanup(transport.stop)

    async def candidate(self, text, timeline):
        await self.editorial.remember_candidate(text, {
            'diary': True, 'kind': '鱼世界生活',
            'world_life': {'date': '2026-01-16', 'source': 'world_history', 'timeline': timeline},
        })

    async def test_first_panel_keeps_adjacent_pose_without_borrowing_another_persons_action(self):
        text = ('上午我在溪边捡了会儿石头，蹲在那儿挑了半天。路过的游客撑起一把红伞。'
                '后来我在厨房折纸飞机。晚上在陶坊补好了白瓷杯。')
        await self.candidate(text, [
            '08:30  在溪边捡石头：溪边的石头都被水磨圆了',
            '13:40  完成：在厨房冲洗锅柄',
            '19:10  完成：在陶坊补好了白瓷杯',
        ])
        await prepare_post_images(self.context, text, editorial=self.editorial, layout='collage')
        self.generate.assert_awaited_once()
        prompt = self.generate.await_args.args[1]
        first, last = prompt.split('第2格', 1)
        self.assertIn('08:30', first)
        self.assertIn('蹲在那儿挑了半天', first)
        self.assertNotIn('白瓷杯', first)
        self.assertIn('19:10', last)
        self.assertNotIn('蹲在那儿', last)
        for unsupported in ('红伞', '纸飞机', '锅柄', '第3格'):
            self.assertNotIn(unsupported, prompt)

    async def test_same_setting_or_object_does_not_substitute_for_actor_and_action(self):
        for text, row in [
            ('今晚在厨房折纸飞机。', '完成：在厨房冲洗锅柄'),
            ('我在厨房敲碎白瓷杯。', '完成：在厨房冲洗白瓷杯'),
            ('店员在厨房冲洗锅柄。', '完成：在厨房冲洗锅柄'),
            ('我没有冲洗锅柄。', '完成：在厨房冲洗锅柄'),
        ]:
            with self.subTest(text=text):
                await self.candidate(text, ['18:10  ' + row])
                with self.assertRaises(ValueError):
                    await prepare_post_images(self.context, text, editorial=self.editorial)
        self.generate.assert_not_awaited()
        text = '我在厨房慢慢冲洗锅柄。'
        await self.candidate(text, ['18:10  完成：在厨房冲洗锅柄'])
        await prepare_post_images(self.context, text, editorial=self.editorial)
        self.generate.assert_awaited_once()
        self.assertIn('慢慢冲洗锅柄', self.generate.await_args.args[1])
        self.assert_life_portrait(self.generate.await_args)

    async def test_looking_while_holding_a_cup_and_watching_a_bystander_have_different_subjects(self):
        text = '我在窗边捧着杯子看着水面。'
        await self.candidate(text, ['08:10  完成：在窗边捧着杯子看着水面'])
        await prepare_post_images(self.context, text, editorial=self.editorial)
        self.assert_life_portrait(self.generate.await_args)
        text = '我看见店员在厨房冲洗锅柄。'
        await self.candidate(text, ['16:20  事件：店员在厨房冲洗锅柄'])
        await prepare_post_images(self.context, text, editorial=self.editorial)
        self.assertIsNone(self.generate.await_args.kwargs['reference'])
        self.assertIn('店员在厨房冲洗锅柄', self.generate.await_args.args[1])

    async def test_camera_request_selects_the_named_moment_and_honors_only_an_explicit_costume_change(self):
        text = '早上在钟楼修好铜铃。晚上回家喝姜汤，辣得额头冒汗。'
        await self.candidate(text, ['08:00  换了衣服：灰蓝色工装', '09:05  完成：在钟楼修好铜铃',
                                    '17:00  换了衣服：深绿色绒衣', '17:20  完成：回家喝姜汤'])
        for brief, expected, excluded in [
            ('从侧面画她喝姜汤', '深绿色绒衣', None),
            ('从侧面画她喝姜汤，把衣服换成明黄色雨衣', '明黄色雨衣', '深绿色绒衣'),
        ]:
            with self.subTest(brief=brief):
                self.generate.reset_mock()
                paths = await prepare_post_images(self.context, text, image_prompt=brief,
                                                  editorial=self.editorial)
                self.assertEqual(len(paths), 1)
                self.generate.assert_awaited_once()
                request = self.generate.await_args
                self.assert_life_portrait(request)
                prompt = request.args[1]
                for detail in ('17:20', '姜汤', '侧面', expected):
                    self.assertIn(detail, prompt)
                for detail in ('铜铃', '灰蓝色工装', text):
                    self.assertNotIn(detail, prompt)
                if excluded:
                    self.assertNotIn(excluded, prompt)

        self.generate.reset_mock()
        await prepare_post_images(self.context, text, image_prompt='从侧面拍', layout='collage',
                                  editorial=self.editorial)
        self.generate.assert_awaited_once()
        prompt = self.generate.await_args.args[1]
        self.assertIn('侧面', prompt)
        first, second = prompt.split('第2格', 1)
        self.assertIn('灰蓝色工装', first)
        self.assertNotIn('深绿色绒衣', first)
        self.assertIn('深绿色绒衣', second)
        self.assertNotIn('灰蓝色工装', second)

    async def test_camera_request_for_drinking_uses_the_completed_moment_and_its_actual_subject(self):
        text = ('清早我在花房剪了一束月季。晚上煮了碗米汤，米汤暖暖的，喝完额头冒汗。'
                '后来我看见摊主在集市数铜币。')
        await self.candidate(text, [
            '08:10  完成：在花房剪了一束月季',
            '18:00  换了衣服：烟灰色工作衫',
            '18:40  开始：煮一碗米汤喝',
            '18:45  换了衣服：靛蓝色棉衣',
            '18:50  煮一碗米汤喝：米汤暖暖的，喝完额头冒汗',
            '19:40  事件：摊主在集市数铜币',
        ])
        await prepare_post_images(self.context, text, editorial=self.editorial, image_prompt='从侧面画她喝米汤')
        self.generate.assert_awaited_once()
        request = self.generate.await_args
        self.assert_life_portrait(request)
        for detail in ('18:50', '侧面', '喝完额头冒汗', '靛蓝色棉衣'):
            self.assertIn(detail, request.args[1])
        for unrelated in ('烟灰色工作衫', '铜币', '月季'):
            self.assertNotIn(unrelated, request.args[1])

        self.generate.reset_mock()
        await prepare_post_images(self.context, text, editorial=self.editorial, image_prompt='从侧面拍摊主数铜币')
        self.generate.assert_awaited_once()
        request = self.generate.await_args
        self.assertIsNone(request.kwargs['reference'])
        self.assertIn('19:40', request.args[1])
        self.assertIn('铜币', request.args[1])
        self.assertNotIn('靛蓝色棉衣', request.args[1])
        self.assertNotIn('米汤', request.args[1])

    async def test_named_resident_wins_over_an_earlier_bystander_doing_the_same_action(self):
        text = '上午我看见摊主在喝米汤。晚上我在家喝米汤。'
        await self.candidate(text, ['09:10  事件：摊主在喝米汤',
                                    '18:20  换了衣服：金棕色毛衣', '18:50  完成：在家喝米汤'])
        await prepare_post_images(self.context, text, editorial=self.editorial,
                                  image_prompt='从侧面画听澜本人喝米汤')
        self.generate.assert_awaited_once()
        request = self.generate.await_args
        self.assert_life_portrait(request)
        for detail in ('18:50', '金棕色毛衣', '喝米汤'):
            self.assertIn(detail, request.args[1])
        self.assertNotIn('摊主', request.args[1])
        self.assertNotIn('09:10', request.args[1])

    async def test_separate_layout_keeps_two_individual_scenes_in_time_order(self):
        text = '晚上回家补好了纸鸢的竹骨。下午到钟楼给铜铃换了红绳。上午在陶坊给白瓷杯画了一圈波纹。'
        await self.candidate(text, [
            '09:15  完成：在陶坊给白瓷杯画了一圈波纹',
            '15:40  完成：到钟楼给铜铃换了红绳',
            '19:25  完成：回家补好了纸鸢的竹骨',
            '20:00  完成：整理邮票册',
        ])
        paths = await prepare_post_images(self.context, text, editorial=self.editorial, daily_album=True,
                                          layout='separate')
        self.assertEqual(self.generate.await_count, 2)
        scenes = ('白瓷杯', '铜铃', '纸鸢')
        selected = []
        for request in self.generate.await_args_list:
            prompt = request.args[1]
            matches = [i for i, item in enumerate(scenes) if item in prompt]
            self.assertEqual(len(matches), 1, prompt)
            selected.extend(matches)
            self.assertNotIn('邮票册', prompt)
            self.assert_life_portrait(request)
        self.assertLess(selected[0], selected[1])
        self.assertEqual(len(set(paths)), 2)
        for path in paths:
            self.assertNotEqual(Path(path).read_bytes(), self.sheet.read_bytes())

    async def test_three_supported_moments_share_one_collage_with_panel_specific_identity_and_clothing(self):
        text = ('晚上回家补好了纸鸢的竹骨。下午看到旧船坞的紫色浮标在水面摇晃。'
                '上午在陶坊给白瓷杯画了一圈波纹。希望下周会更有耐心。')
        morning = '09:15  完成：在陶坊给白瓷杯画了一圈波纹'
        harbor = '13:05  事件：旧船坞的紫色浮标在水面摇晃'
        evening = '19:25  完成：回家补好了纸鸢的竹骨'
        await self.candidate(text, [
            '08:00  换了衣服：赭石色工装外套', morning, harbor,
            '18:20  换了衣服：松绿色绒衣', evening, '20:10  完成：整理邮票册',
        ])
        with patch.object(self.editorial, 'world_cover_outfit',
                          wraps=self.editorial.world_cover_outfit) as outfit:
            paths = await prepare_post_images(self.context, text, editorial=self.editorial, daily_album=True)
        self.generate.assert_awaited_once()
        self.assertEqual(len(paths), 1)
        self.assertTrue(Path(paths[0]).is_file())
        request = self.generate.await_args
        self.assert_life_portrait(request)
        self.assertEqual([call.args[1] for call in outfit.await_args_list], [morning, evening])
        prompt = request.args[1]
        self.assertIn('主画面', prompt)
        self.assertIn('小分镜', prompt)
        self.assertIn('听澜露脸的格子里始终是同一个人', prompt)
        for excluded in ('希望下周会更有耐心', '邮票册', '不分格', '不拼贴', '单一镜头铺满画幅'):
            self.assertNotIn(excluded, prompt)
        _, first = prompt.split('第1格', 1)
        first, second = first.split('第2格', 1)
        second, third = second.split('第3格', 1)
        self.assertIn('冬季，上午', first)
        self.assertIn('冬季，正午', second)
        self.assertIn('冬季，夜晚', third)
        self.assertNotIn('夜景', first)
        for panel, record, details, excluded in (
            (first, morning, ('白瓷杯', '赭石色工装外套'), ('紫色浮标', '纸鸢', '松绿色绒衣')),
            (second, harbor, ('紫色浮标', '镜头后'), ('白瓷杯', '纸鸢', '赭石色工装外套', '松绿色绒衣')),
            (third, evening, ('纸鸢', '松绿色绒衣'), ('紫色浮标', '白瓷杯', '赭石色工装外套')),
        ):
            self.assertIn(record, panel)
            for word in details:
                self.assertIn(word, panel)
            for word in excluded:
                self.assertNotIn(word, panel)

    async def test_scenery_only_collage_uses_no_face_or_wardrobe(self):
        details = ['旧船坞的紫色浮标在水面摇晃', '城南钟楼的铜钟落着一层霜', '果园的木篱笆上挂着一盏纸灯']
        text = '。'.join(details) + '。'
        await self.candidate(text, [f'{time}  事件：{detail}'
                                   for time, detail in zip(('07:10', '13:05', '19:25'), details)])
        with patch.object(self.editorial, 'world_cover_outfit', new=AsyncMock()) as outfit:
            paths = await prepare_post_images(self.context, text, editorial=self.editorial, daily_album=True)
        outfit.assert_not_awaited()
        self.generate.assert_awaited_once()
        request = self.generate.await_args
        self.assertEqual(len(paths), 1)
        self.assertIsNone(request.kwargs['reference'])
        self.assertIn('第3格', request.args[1])
        for detail in details:
            self.assertIn(detail, request.args[1])

    async def test_separate_life_portrait_and_landscape_only_attach_reference_to_the_portrait(self):
        text = '早上我坐在陶坊给白瓷杯上釉。下午看到旧船坞的紫色浮标在水面摇晃。'
        await self.candidate(text, ['09:15  完成：坐在陶坊给白瓷杯上釉',
                                    '13:05  事件：旧船坞的紫色浮标在水面摇晃'])
        paths = await prepare_post_images(self.context, text, editorial=self.editorial, layout='separate')
        self.assertEqual(len(set(paths)), 2)
        portrait, harbor = self.generate.await_args_list
        self.assertIn('白瓷杯', portrait.args[1])
        self.assert_life_portrait(portrait)
        self.assertIn('紫色浮标', harbor.args[1])
        self.assertIn('镜头后', harbor.args[1])
        self.assertIsNone(harbor.kwargs['reference'])

    async def test_rear_view_with_a_standing_action_uses_only_her_visible_traits(self):
        scene = '听澜背对镜头站在书架前，穿浅色开衫。'
        await prepare_post_images(self.context,'雨天选画册。',image_prompt=scene)
        call = self.generate.await_args
        self.assertIsNone(call.kwargs['reference'])
        self.assertIn('腰后伸出一条蓝白鲸尾',call.args[1])
        self.assertIn(scene,call.args[1])
        await prepare_post_images(self.context,'今天拍了听澜的背影。',image_prompt='只看思思的背影和门前那把伞。')
        self.assertNotIn('腰后伸出一条蓝白鲸尾',self.generate.await_args.args[1])
        self.assertIsNone(self.generate.await_args.kwargs['reference'])
        await prepare_post_images(self.context,'试衣镜。',image_prompt='听澜背对镜头站在镜前，镜中映出听澜的正脸。')
        self.assertEqual(self.generate.await_args.kwargs['reference'],self.sheet)

    async def test_manual_group_photo_preserves_both_people_and_their_requested_outfits(self):
        scene = '听澜和思思在窗边合影，听澜穿深绿外套，思思戴黄色围巾。'
        event = NS(message_str='发空间，画一张听澜和思思的合影', get_messages=lambda: [])
        paths = await prepare_post_images(self.context, '朋友来了。', event, image_prompt=scene)
        self.generate.assert_awaited_once()
        call = self.generate.await_args
        self.assert_life_portrait(call)
        self.assertIn(scene, call.args[1])
        self.assertIn('只', call.args[1].split('合影', 1)[1])
        self.assertNotEqual(Path(paths[0]).read_bytes(), self.sheet.read_bytes())

    async def test_owner_can_omit_the_face_reference_for_one_qzone_portrait(self):
        event = NS(message_str='发空间自拍，这次不用脸部参考图', get_messages=lambda: [])
        await prepare_post_images(self.context, '窗边自拍', event, image_prompt='听澜靠窗看书', shows_face=True)
        self.generate.assert_awaited_once()
        self.assertIsNone(self.generate.await_args.kwargs['reference'])
        self.assertIn('蓝紫色长发的女孩', self.generate.await_args.args[1])
        await prepare_post_images(self.context, '窗边自拍', image_prompt='听澜靠窗看书', shows_face=True)
        self.assertEqual(self.generate.await_count, 2)
        self.assert_life_portrait(self.generate.await_args)

    async def test_qzone_does_not_supply_tinglans_likeness_to_another_person_or_an_unseen_face(self):
        for scene in ('思思的自拍，只有她一个人。', '只拍听澜的背影，不露脸。', '听澜拍下杯沿，只露手。'):
            with self.subTest(scene=scene):
                self.generate.reset_mock()
                await prepare_post_images(self.context, '这张照片记个念。', image_prompt=scene)
                self.generate.assert_awaited_once()
                call = self.generate.await_args
                self.assertIsNone(call.kwargs['reference'])
                self.assertNotIn('蓝紫色长发的女孩', call.args[1])
                self.assertIn(scene, call.args[1])

    async def test_two_distinct_moments_allow_a_requested_collage_and_default_to_two_photos(self):
        text = '清早我在花房剪了一束月季。晚上我坐在陶坊给白瓷杯上釉。'
        await self.candidate(text, ['07:10  完成：在花房剪了一束月季', '19:15  完成：坐在陶坊给白瓷杯上釉'])
        paths = await prepare_post_images(self.context, text, editorial=self.editorial, daily_album=True)
        self.assertEqual(len(set(paths)), 2)
        morning, evening = (request.args[1] for request in self.generate.await_args_list)
        self.assertIn('月季', morning)
        self.assertNotIn('白瓷杯', morning)
        self.assertIn('白瓷杯', evening)
        self.assertNotIn('月季', evening)

        self.generate.reset_mock()
        paths = await prepare_post_images(self.context, text, editorial=self.editorial, layout='collage')
        self.generate.assert_awaited_once()
        self.assertEqual(len(paths), 1)
        first, second = self.generate.await_args.args[1].split('第2格', 1)
        self.assertIn('月季', first)
        self.assertIn('白瓷杯', second)
        self.assertNotIn('第3格', second)

    async def test_rewriting_one_activity_does_not_fill_a_second_album_slot(self):
        text = '我坐在陶坊给白瓷杯画格纹。白瓷杯上的格纹总算画完了。'
        await self.candidate(text, [
            '09:00  开始：坐在陶坊给白瓷杯画格纹',
            '09:15  完成：坐在陶坊给白瓷杯画格纹',
            '16:20  完成：在花园修剪月季',
        ])
        for layout in ('auto', 'collage'):
            with self.subTest(layout=layout):
                self.generate.reset_mock()
                paths = await prepare_post_images(self.context, text, editorial=self.editorial,
                                                  daily_album=True, layout=layout)
                self.generate.assert_awaited_once()
                self.assertEqual(len(paths), 1)
                self.assertNotIn('月季', self.generate.await_args.args[1])
                self.assertNotIn('第2格', self.generate.await_args.args[1])

    async def test_one_failed_album_image_preserves_the_other_without_retry(self):
        text = '我在陶坊给白瓷杯画格纹。晚上回钟楼给铜铃换红绳。'
        await self.candidate(text, ['09:15  完成：在陶坊给白瓷杯画格纹', '19:30  完成：回钟楼给铜铃换红绳'])
        rendered = self.generate.return_value
        for failed in (0, 1):
            with self.subTest(failed=failed):
                self.generate.reset_mock()
                responses = [rendered, rendered]
                responses[failed] = adapter.DrawingError('synthetic image failure')
                self.generate.side_effect = responses
                paths = await prepare_post_images(self.context, text, editorial=self.editorial, daily_album=True)
                self.assertEqual(self.generate.await_count, 2)
                self.assertEqual(len(paths), 1)
                self.assertTrue(Path(paths[0]).is_file())

    async def test_scenery_does_not_attach_the_photographer_face(self):
        text = '旧船坞的紫色浮标在水面摇晃。'
        self.editorial.world_cover_outfit = AsyncMock(side_effect=AssertionError('scenery requested wardrobe history'))
        for entry in ('13:05  事件：旧船坞的紫色浮标在水面摇晃', '13:05  到达：旧船坞的紫色浮标旁'):
            with self.subTest(entry=entry):
                self.generate.reset_mock()
                await self.candidate(text, [entry])
                await prepare_post_images(self.context, text, editorial=self.editorial)
                self.generate.assert_awaited_once()
                self.assertIn('紫色浮标', self.generate.await_args.args[1])
                self.assertIsNone(self.generate.await_args.kwargs['reference'])
        self.editorial.world_cover_outfit.assert_not_awaited()

    async def test_character_cover_uses_the_last_change_before_the_selected_event(self):
        text = '上午在陶坊给白瓷杯画了一圈波纹。晚上在书桌旁折纸。'
        await self.candidate(text, [
            '07:10  换了衣服：丁香色棉衫',
            '08:50  换了衣服：赭石色工装外套',
            '09:15  完成：在陶坊给白瓷杯画了一圈波纹',
            '09:15  换了衣服：橘色雨披',
            '18:40  换了衣服：松绿色绒衣',
            '19:30  完成：在书桌旁折纸',
        ])
        await prepare_post_images(self.context, text, editorial=self.editorial, daily_album=True)
        self.assertEqual(self.generate.await_count, 2)
        morning, evening = (call.args[1] for call in self.generate.await_args_list)
        self.assertIn('赭石色工装外套', morning)
        self.assertIn('白瓷杯', morning)
        self.assertIn('松绿色绒衣', evening)
        self.assertIn('折纸', evening)
        for prompt, excluded in ((morning, ('松绿色绒衣', '折纸')), (evening, ('赭石色工装外套', '白瓷杯'))):
            for other in (*excluded, '丁香色棉衫', '橘色雨披'):
                self.assertNotIn(other, prompt)

    async def test_character_without_verified_clothes_never_borrows_a_later_outfit(self):
        text = '我坐在陶坊给杯子画格纹。'
        selected = '09:15  完成：坐在陶坊给杯子画格纹'
        await self.candidate(text, [selected, '19:00  换了衣服：紫红色绒衣'])
        await prepare_post_images(self.context, text, editorial=self.editorial)
        self.generate.assert_awaited_once()
        prompt = self.generate.await_args.args[1]
        self.assertNotIn('紫红色绒衣', prompt)
        self.assertIn('格纹', prompt)
        self.assertIn('衣着留在取景范围外', prompt)
        self.assert_life_portrait(self.generate.await_args)

    async def test_diary_uses_older_history_page_and_skips_an_unfinished_change(self):
        text = '我坐在陶坊给杯子画格纹。'
        selected = '09:15  完成：坐在陶坊给杯子画格纹'
        await self.candidate(text, [selected, '18:40  换了衣服：松绿色绒衣'])
        pages = {
            None: [selected, '09:15  换了衣服：橘色雨披', '18:40  换了衣服：松绿色绒衣',
                   '—— 更早的：before=earlier-fixture'],
            'earlier-fixture': ['07:20  换了衣服：丁香色棉衫', '08:50  换了衣服：赭石色工装外套',
                                '09:10  开始：试穿紫色斗篷'],
        }

        async def read_page(*, tool_name, arguments, **kwargs):
            self.assertEqual(tool_name, 'world_history')
            self.assertEqual(arguments['date'], '2026-01-16')
            self.assertEqual(arguments['limit'], 30)
            lines = pages[arguments.get('before')]
            return CallToolResult(content=[TextContent(type='text', text='\n'.join(lines))])

        read = AsyncMock(side_effect=read_page)
        tool = MCPTool(Tool(name='world_history', inputSchema={'type': 'object'}),
                       NS(call_tool_with_reconnect=read), 'fish-world')
        manager = NS(get_func=lambda name: tool if name == 'world_history' else None)
        fish = FishWorldPlugin(NS(get_llm_tool_manager=lambda: manager), {'enabled': True})
        plugins = {'astrbot_plugin_fishworld': fish, 'astrbot_plugin_dafeiyu_draw': self.draw}
        self.context.get_registered_star = lambda name: NS(activated=True, star_cls=plugins[name])
        self.editorial.context = self.context
        await prepare_post_images(self.context, text, editorial=self.editorial)
        self.assertEqual([call.kwargs['arguments'].get('before') for call in read.await_args_list],
                         [None, 'earlier-fixture'])
        self.generate.assert_awaited_once()
        prompt = self.generate.await_args.args[1]
        self.assertIn('赭石色工装外套', prompt)
        for other in ('橘色雨披', '松绿色绒衣', '丁香色棉衫', '紫色斗篷'):
            self.assertNotIn(other, prompt)

    async def test_missing_face_sheet_blocks_only_an_explicit_likeness_request(self):
        self.enterContext(patch.object(framing, 'STORY_REFERENCE', None))
        text = '我坐在陶坊里给白瓷杯画了一圈波纹。'
        await self.candidate(text, ['09:15  完成：坐在陶坊里给白瓷杯画了一圈波纹'])
        self.sheet.unlink()
        with self.assertRaises(adapter.DrawingError):
            await prepare_post_images(self.context, text, editorial=self.editorial,
                                      owner_direction='按脸部参考图画听澜', shows_face=True)
        self.generate.assert_not_awaited()
        self.assertEqual(list(self.draw.image_dir.iterdir()), [])
        await prepare_post_images(self.context, text, editorial=self.editorial)
        self.generate.assert_awaited_once()
        self.assertIsNone(self.generate.await_args.kwargs['reference'])
        self.assertIn('蓝紫色长发的女孩', self.generate.await_args.args[1])

    async def test_qzone_prefers_private_reference_and_can_use_one_legacy_portrait(self):
        legacy = self.sheet.parents[1] / 'dafeiyu/media/drawing/tinglan-reference.jpg'
        legacy.parent.mkdir(parents=True)
        PillowImage.new('RGB', (16, 24), 'purple').save(legacy)
        with patch.object(framing, 'STORY_REFERENCE', legacy):
            await prepare_post_images(self.context, '听澜和思思的合影', shows_face=True)
            self.assertEqual(self.generate.await_args.kwargs['reference'], self.sheet)
            self.sheet.unlink()
            paths = await prepare_post_images(self.context, '听澜和思思的合影', shows_face=True)
        self.assertEqual(self.generate.await_count, 2)
        self.assertEqual(self.generate.await_args.kwargs['reference'], legacy)
        prompt = self.generate.await_args.args[1]
        for assumed_layout in ('四张头像', '上排睁眼', '右下的小图'):
            self.assertNotIn(assumed_layout, prompt)
        self.assertEqual(len(paths), 1)
        with PillowImage.open(paths[0]) as published:
            self.assertEqual(published.size, (18, 18))

    async def test_explicit_image_brief_keeps_a_single_image(self):
        text = '我在陶坊给白瓷杯画格纹。晚上回钟楼给铜铃换红绳。'
        await self.candidate(text, ['09:15  完成：在陶坊给白瓷杯画格纹', '19:30  完成：回钟楼给铜铃换红绳'])
        brief = '只拍窗边的蓝花瓶'
        paths = await prepare_post_images(self.context, text, image_prompt=brief, shows_face=False,
                                          editorial=self.editorial, daily_album=True)
        self.generate.assert_awaited_once()
        self.assertEqual(len(paths), 1)
        self.assertIn(brief, self.generate.await_args.args[1])
        self.assertIsNone(self.generate.await_args.kwargs['reference'])
        self.assertNotIn('白瓷杯', self.generate.await_args.args[1])
        self.assertNotIn('铜铃', self.generate.await_args.args[1])

    async def test_attached_photo_takes_precedence_over_the_diary(self):
        text = '我坐在陶坊里给白瓷杯画了一圈波纹。'
        await self.candidate(text, ['09:15  完成：坐在陶坊里给白瓷杯画了一圈波纹'])
        url = 'https://example.invalid/my-cup.jpg'
        event = NS(message_str='配我发的这张图', get_messages=lambda: [Image.fromURL(url)])
        paths = await prepare_post_images(
            self.context, text, event=event, editorial=self.editorial, require_supplied=True,
            daily_album=True, layout='collage', image_prompt='从侧面画她给白瓷杯画花纹')
        self.assertEqual(paths, [url])
        self.generate.assert_not_awaited()


class PhotoLife(unittest.IsolatedAsyncioTestCase):
    async def test_scheduled_photo_uses_one_existing_image_call_and_remembers_story_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            now=[agenda.stamp()];value=agenda.day_plan(1)
            value['items'][0]['activity']=agenda.choice(kind='drawing',presentation='story_photo',title='南桥街角',question='拍下雨后街灯照在路面上的一刻')
            provider=NS(text_chat=AsyncMock(side_effect=[agenda.response(value),agenda.response(agenda.generated())]))
            with patch('data.plugins.dafeiyu_life.life.time.time',side_effect=lambda:now[0]):
                life,engine=agenda.fixture(Path(tmp),now,provider)
                art=Path(tmp)/'fake-photo.jpg';art.write_bytes(b'isolated photo artifact'*100)
                drawing=NS(generate_for_qzone=AsyncMock(return_value=str(art)));lookup=engine.context.get_registered_star
                engine.context.get_registered_star=lambda name:NS(activated=True,star_cls=drawing) if name=='astrbot_plugin_dafeiyu_draw' else lookup(name)
                await engine.plan_next_day();now[0]=agenda.stamp(7,9)
                self.assertTrue((await engine.advance())['advanced']);drawing.generate_for_qzone.assert_awaited_once()
                self.assertEqual(drawing.generate_for_qzone.await_args.kwargs['presentation'],'story_photo')
                self.assertEqual(provider.text_chat.await_count,2)
                work=life.public_context();self.assertEqual(work['presentation'],'story_photo')
                self.assertEqual(self_state(work)['verified_completed']['content_nature'],'fictional_photo')
                self.assertEqual(life.public_context_for_day(now[0])['production'],'generated_image')
                self.assertEqual(own_experiences(life,now=now[0])[0]['payload']['activity_context'],'character_photograph_with_generated_image_artifact')

    async def test_qzone_uses_the_same_photo_view_without_a_second_generation(self):
        drawing=NS(generate_for_qzone=AsyncMock(return_value='/synthetic/photo.jpg'))
        context=NS(get_registered_star=lambda name:NS(activated=True,star_cls=drawing))
        result=await prepare_post_images(context,'角色生活里的雨后街角')
        self.assertEqual(result,['/synthetic/photo.jpg']);drawing.generate_for_qzone.assert_awaited_once()
        self.assertIn('角色生活里的雨后街角',drawing.generate_for_qzone.await_args.args[0])
        self.assertNotIn('二维动画插画',drawing.generate_for_qzone.await_args.args[0])
        self.assertEqual(drawing.generate_for_qzone.await_args.kwargs['presentation'],'story_photo')


if __name__=='__main__':unittest.main()
