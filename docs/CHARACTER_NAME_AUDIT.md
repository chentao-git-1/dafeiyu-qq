# 角色名与角色背景核查

## 本次统一命名改动

位置取自任务 D 提交的差异。每项列出修改前与修改后的行号，+0 表示删除。完整上下文可在该提交的文件差异中查看。

| 路径 | 原行 → 新行（起始行及行数） |
| --- | --- |
| `README.md` | 51 → 51 |
| `docs/ARCHITECTURE.md` | 103,0 → 104,2 |
| `docs/INTEREST_CONTEXT_AND_AGENDA.md` | 5 → 5 |
| `docs/LINWAN_BACKGROUND.md` | 2,0 → 3,2 / 5 → 7 |
| `docs/NATURAL_DIALOGUE.md` | 35 → 35 |
| `docs/NEXT_STEPS.md` | 7 → 7 |
| `docs/PLAN.md` | 106 → 106 |
| `docs/RELATIONSHIP_MEMORY.md` | 5 → 5 |
| `docs/STORY_PHOTOGRAPHY.md` | 1 → 1 / 5 → 5 / 9 → 9 |
| `persona/live.md` | 2 → 2 |
| `plugins/astrbot_plugin_dafeiyu_balance/README.md` | 13 → 13 |
| `plugins/astrbot_plugin_dafeiyu_draw/README.md` | 1 → 1 / 9 → 9 / 20 → 20 |
| `plugins/astrbot_plugin_dafeiyu_draw/metadata.yaml` | 2 → 2 / 4 → 4 |
| `plugins/astrbot_plugin_dafeiyu_sing/README.md` | 1 → 1 / 11 → 11 |
| `plugins/astrbot_plugin_dafeiyu_sing/main.py` | 111 → 111 / 248 → 248 |
| `plugins/astrbot_plugin_dafeiyu_sing/metadata.yaml` | 2 → 2 / 4 → 4 |
| `plugins/astrbot_plugin_qzone/core/editorial.py` | 109 → 108,0 / 111 → 109,0 / 118 → 115,0 |
| `plugins/astrbot_plugin_qzone/core/llm_action.py` | 125 → 125 |
| `plugins/astrbot_plugin_qzone/main.py` | 975 → 975 |
| `plugins/astrbot_plugin_qzone/metadata.yaml` | 5 → 5 |
| `plugins/dafeiyu_bailian_tts/README.md` | 1 → 1 |
| `plugins/dafeiyu_bailian_tts/breeze.py` | 115 → 115 |
| `plugins/dafeiyu_bailian_tts/main.py` | 151 → 151 / 202 → 202 |
| `plugins/dafeiyu_bailian_tts/metadata.yaml` | 2 → 2 / 4 → 4 |
| `plugins/dafeiyu_companion/metadata.yaml` | 2 → 2 |
| `plugins/dafeiyu_dialogue/companion_scene.py` | 73 → 73 / 136 → 136 / 174 → 174 |
| `plugins/dafeiyu_dialogue/conversation_clock.py` | 17 → 17 / 31 → 31 / 47,0 → 48,2 / 70 → 72 / 101 → 103 |
| `plugins/dafeiyu_dialogue/main.py` | 60 → 60 / 963 → 963,2 / 1047 → 1048 |
| `plugins/dafeiyu_dialogue/metadata.yaml` | 4 → 4 |
| `plugins/dafeiyu_friend_gate/main.py` | 178 → 178 |
| `plugins/dafeiyu_friend_gate/metadata.yaml` | 2 → 2 |
| `plugins/dafeiyu_life/life.py` | 310,2 → 310 |
| `plugins/dafeiyu_life/main.py` | 16 → 16 / 106 → 105,0 / 109 → 108 / 134,2 → 133,2 / 171,2 → 170,2 / 178,2 → 177 |
| `plugins/dafeiyu_life/metadata.yaml` | 4 → 4 |
| `plugins/dafeiyu_mention_guard/README.md` | 5 → 5 |
| `plugins/dafeiyu_message_routes/README.md` | 1 → 1 |
| `plugins/dafeiyu_message_routes/main.py` | 38 → 38 / 59 → 59 |
| `plugins/dafeiyu_message_routes/metadata.yaml` | 2 → 2 / 4 → 4 |
| `plugins/dafeiyu_natural_chat/main.py` | 85,7 → 85 |
| `plugins/dafeiyu_runtime/main.py` | 77 → 77 / 272 → 272 |
| `plugins/dafeiyu_runtime/metadata.yaml` | 2 → 2 |
| `plugins/dafeiyu_social/main.py` | 144 → 144 / 236 → 236 / 344 → 344 |
| `plugins/dafeiyu_social/metadata.yaml` | 2,2 → 2,2 |
| `plugins/pic_toolbox/main.py` | 63 → 63 |
| `plugins/pic_toolbox/metadata.yaml` | 4 → 4 |
| `pyproject.toml` | 7 → 7 |
| `src/dafeiyu/__init__.py` | 3 → 3 |
| `src/dafeiyu/balance/reply_context.py` | 29 → 29 / 35 → 35 / 73 → 73 / 88 → 88 / 90 → 90 |
| `src/dafeiyu/dialogue/context_builder.py` | 25 → 25 / 70,2 → 70,2 |
| `src/dafeiyu/dialogue/persona.py` | 36 → 36 / 80,0 → 81 |
| `src/dafeiyu/life/agenda.py` | 39 → 38,0 / 45 → 43,0 / 50 → 47,0 |
| `src/dafeiyu/life/world_profile.json` | 7 → 7 / 17 → 17 / 24 → 24 |
| `src/dafeiyu/memory/continuity.py` | 15 → 15 / 86 → 86 / 93 → 93 / 121 → 121 |
| `src/dafeiyu/memory/exchanges.py` | 13 → 13 |
| `src/dafeiyu/memory/interaction.py` | 21 → 21 |
| `src/dafeiyu/memory/memory.py` | 28 → 28 |
| `src/dafeiyu/memory/recall_guard.py` | 58 → 58 |
| `src/dafeiyu/runtime/outbound.py` | 50 → 50 / 169 → 169 / 186 → 186 / 191 → 191 |
| `tests/test_autonomy_pacing.py` | 74 → 74,2 |
| `tests/test_character_identity.py` | 0,0 → 1,27 |
| `tests/test_semantic_dialogue.py` | 213 → 213 / 491 → 491 |
| `tests/test_topic_variety.py` | 97 → 97 |

## 整个仓库保留的匹配

以下是交付版本中逐文件的匹配行号，包括框架、测试和文档的检查结果。可用 `git grep -InEi "鲸鲸|小鲸鱼|jingjing|临湾|南桥区|海边小屋" -- . ":!docs/CHARACTER_NAME_AUDIT.md"` 复核。核查清单自身不计入。

| 路径 | 全部匹配行 | 保留原因 |
| --- | --- | --- |
| `docs/ARCHITECTURE.md` | 105 | 配置、接口说明或历史资料 |
| `docs/AUTONOMY_PACING.md` | 10 | 配置、接口说明或历史资料 |
| `docs/CHANGELOG.md` | 9、13 | 原版上线记录 |
| `docs/CONTEXT_ECHO_FIX.md` | 3、19 | 配置、接口说明或历史资料 |
| `docs/FISH_WORLD.md` | 29 | 配置、接口说明或历史资料 |
| `docs/LINWAN_BACKGROUND.md` | 1、7、17、19、21 | 配置、接口说明或历史资料 |
| `docs/NEXT_STEPS.md` | 5、7 | 配置、接口说明或历史资料 |
| `docs/NIGHTLY_AGENDA.md` | 25 | 配置、接口说明或历史资料 |
| `docs/PHOTO_CONTENT_MEMORY.md` | 5 | 配置、接口说明或历史资料 |
| `docs/PLAN.md` | 30 | 配置、接口说明或历史资料 |
| `docs/STORY_PHOTOGRAPHY.md` | 5 | 配置、接口说明或历史资料 |
| `persona/live.md` | 21、23、29、31、37、39 | 现有结构标记 |
| `plugins/astrbot_plugin_dafeiyu_balance/main.py` | 165、174、179 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/astrbot_plugin_dafeiyu_draw/README.md` | 20 | 配置、接口说明或历史资料 |
| `plugins/astrbot_plugin_dafeiyu_draw/main.py` | 357 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/astrbot_plugin_dafeiyu_sing/main.py` | 60、110–111 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/astrbot_plugin_dafeiyu_voice_request/main.py` | 132、138 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/astrbot_plugin_qzone/core/own_space.py` | 25、145、173、207–208、216 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/astrbot_plugin_qzone/core/public_material.py` | 128 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_bailian_tts/breeze.py` | 90、93 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_bailian_tts/main.py` | 112、116、143、155、178、188、190、196 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_companion/main.py` | 206、212、365、383、393、396、406 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_dialogue/action_continuity.py` | 977 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_dialogue/companion_scene.py` | 73、136、174 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_dialogue/conversation_clock.py` | 48 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_dialogue/generation_workflow.py` | 595、616 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_dialogue/main.py` | 242、346、413 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_dialogue/prompt_cache.py` | 13、33 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_life/main.py` | 21、158、164–165、170、173–174、185、188、191、274 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_natural_chat/main.py` | 46、164、186、190、215、289、295–297、299–300、303–304、309–310、317、319、327、331、333、342、349–350、364、368–369、380–381、394、399、402、424、441、448、457、492、498、504、507、517–518、523、527、536–537、549、552、555、573、576、586、590、593、608、610、615、621、631 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_runtime/main.py` | 272、552 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_runtime/private_outbound.py` | 116、125、128、130、134–135 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_social/main.py` | 144 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/dafeiyu_ux_guard/main.py` | 156、160 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `plugins/pic_toolbox/main.py` | 63 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `scripts/evaluate_dialogue.py` | 102 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/balance/reply_context.py` | 29、73、88、90 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/dialogue/generation.py` | 43 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/dialogue/persona.py` | 34、36、64、66、72、75、77、81、106、115、125、139、153 | 旧卡精确匹配与结构标记 |
| `src/dafeiyu/dialogue/tool_reference.py` | 8、12、18、20、22 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/initiative/schedule_context.py` | 8–9 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/life/topic_context.py` | 6、12 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/life/world_profile.json` | 6–7、9、14、24–26、29、31 | 供 fiction 工具读取的剧情原始资料 |
| `src/dafeiyu/media/voice/expression.py` | 6 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/memory/continuity.py` | 15、93 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/memory/exchanges.py` | 13 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/memory/interaction.py` | 21 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/memory/memory.py` | 28 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/memory/prompt_blocks.py` | 7 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/memory/recall_guard.py` | 58 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/memory/spoken_style.py` | 13–14 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/runtime/outbound.py` | 169、186、191 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `src/dafeiyu/social/cards.py` | 50、52 | 运行接口、已有数据标签、历史输入别名或通用物种用词 |
| `tests/dialogue_scenarios.py` | 91 | 模拟输入、旧卡或接口回归断言 |
| `tests/fixtures/qq_persona_legacy_preface.md` | 1–2 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_autonomy_pacing.py` | 73、75 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_balance_context.py` | 39、80–82、89–90、95–99、121、126 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_breeze_tts.py` | 164–165、167、214 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_character_identity.py` | 13、15、23 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_character_mood.py` | 214 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_cognition.py` | 254、309、360 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_context_echo.py` | 94 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_conversation_continuity.py` | 42、187、228、244、248、250–251、276、285、288 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_crew_chat_context.py` | 79、89、92、98 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_dialogue_fixes.py` | 142–143、150、154、160、164、170、198、204、208、210–211、213、216–217、220 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_evening_native.py` | 73、254 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_interest_agenda_recovery.py` | 29 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_nightly_agenda.py` | 273 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_persona_native.py` | 233、237、239、245、254、266、269、326 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_persona_tuning.py` | 51、67、71、102 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_public_memory_bridge.py` | 121 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_qzone_free_expression.py` | 39 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_recent_life_works.py` | 14、24 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_relationship_memory.py` | 21、240 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_reply_bubbles.py` | 506 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_semantic_dialogue.py` | 194、202、205、215、217、219、228、318、370、377 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_social_followthrough.py` | 121 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_story_photography.py` | 68–69、282、284、300–302、312 | 模拟输入、旧卡或接口回归断言 |
| `tests/test_wake_chat_boundary.py` | 115 | 模拟输入、旧卡或接口回归断言 |
