# 陈听澜离线回归排查 · 2026-12-29

在源码标签 `tinglan-2026.12.29`（`1a4136e`）上重新运行原先未通过的 29 组。28 组共运行 371 项 unittest，出现 48 项断言失败和 22 项异常。另 1 组独立脚本因模拟事件缺少写入方法而中断。

在独立修复分支上复测，原先 29 组全部通过，其中 28 组共 376 项 unittest，另 1 组为鱼世界格式恢复脚本。

**完整回归通过。** 在代码提交 `faac69d` 上，使用项目测试入口分批执行全部 191 个测试文件。189 组共 2,026 项 unittest 通过，另 2 个独立断言脚本正常退出。核心隔离的 11 项架构测试也以 `--core` 单独通过。海湾手账另有 7 项测试通过，未计入上述数字。

## 排查结论

前 5 组涉及运行代码或核心分层，其中几组同时存在测试问题。其余 24 组主要涉及旧行为预期、模拟接口和测试数据。

- **遗忘和隐私**　旧流程会将带问号的全量请求当成删除指令，也会把“所有聊天记忆”识别成按“聊天”二字查找。合成数据复现中，两条记录在问句下都被删除，修复后两条均保留。发件准备阶段不执行删除，也不把明确请求清除的历史再次注入。通过本人、范围和来源校验后才提交语义遗忘。
- **成长证据**　原地修改的回执可能与缓存共用同一个对象。改为保存独立快照。明确解绑与临时读不到数据分开处理，临时故障不会撤销仍有依据的历史倾向。
- **表情和发送**　把依赖 AstrBot 的消息构造移到 QQ 适配层。修复 SQLite 事务退出后连接仍被占用的问题，覆盖已确认、结果不明、重发和拒绝发送。

## 逐组结果

“原失败”合计断言失败与异常。“复测项”是该组全部 unittest 的数量。独立脚本按正常退出和内部断言核验。点击组名可查看测试。

| 序号 | 测试组 | 定位 | 原失败 | 复测项 | 改动及保留的检查 |
| --- | --- | --- | ---: | ---: | --- |
| 1 | [core_architecture](../tests/test_core_architecture.py) | 代码分层 | 1 | 11 | 核心的表情模块在发送函数内导入 AstrBot。将消息链构造移到陪伴插件，核心只管理表情语义和本次发送范围。 |
| 2 | [dialogue_fixes](../tests/test_dialogue_fixes.py) | 遗忘解析 | 1 | 29 | “所有聊天记忆”被当作含“聊天”的主题，问号也可能在判定前被剥掉。改为先检查疑问和引述，再识别全量范围，补测问句、转述、指定主题和明确请求。 |
| 3 | [conversation_continuity](../tests/test_conversation_continuity.py) | 隐私边界与旧预期 | 3 | 31 | 准备上下文不应直接执行删除。明确全量请求不再重新带入旧发件正文，授权后的清理经过实际遗忘入口，旧回执不能重新导入。 |
| 4 | [world_growth_lifecycle](../tests/test_world_growth_lifecycle.py) | 证据有效性与夹具 | 5 | 11 | 缓存持有可变引用，原地更正未被识别，解绑也曾被当成暂时读不到。缓存独立副本，核实解绑后撤销依赖倾向，临时不可用只隐藏。补齐临时档案根目录。 |
| 5 | [tinglan_chibi](../tests/test_tinglan_chibi.py) | 数据库连接与夹具 | 5 | 5 | 事务结束后 SQLite 文件仍被占用。显式关闭选择和回执连接，用 96 张合成图替代私有目录，用真实初始化的发送观察器测试原生表情、收藏、重发及失败回执。 |
| 6 | [activity_progress](../tests/test_activity_progress.py) | 行为预期 | 3 | 6 | 熟悉的话题仍可继续聊。区分明确同意换题、有效主选、无依据的未来承诺和临时进度防重。 |
| 7 | [audit_hardening](../tests/test_audit_hardening.py) | 行为预期 | 1 | 16 | 同一活动状态不代表同一次投递。允许独立表达，增加同一唤醒未获得发送预约时的拦截检查。 |
| 8 | [character_mood](../tests/test_character_mood.py) | 模拟对象 | 14 | 24 | 补齐临时根目录和真实绑定检查，让心情变化、恢复、并发及隐私隔离走完整的持久化路径。 |
| 9 | [city_overview](../tests/test_city_overview.py) | 读取策略 | 1 | 14 | 活动预计结束后直接读取完整状态。验证全量读取超时不沿用已过期的增量游标。 |
| 10 | [direct_chat_and_drawing](../tests/test_direct_chat_and_drawing.py) | 授权范围 | 1 | 15 | 未明确全部的请求不能被模型扩大。分别核验明确全量、模糊请求、他人记录保留和旧消息回填防护。 |
| 11 | [fast_private](../tests/test_fast_private.py) | 模拟对象 | 1 | 8 | 队列状态接口新增收件恢复统计。补齐对象并核对活动数、待写入数和挂钩失效时的状态。 |
| 12 | [fish_world_generation](../tests/test_fish_world_generation.py) | 事件接口 | 脚本异常 | 脚本 | 模拟事件只有读取方法，无法保存解析状态。改成可读写事件，验证有效输入、一次格式恢复以及无关或残缺证据。 |
| 13 | [fishworld_reconnect](../tests/test_fishworld_reconnect.py) | 退避规则 | 1 | 4 | 瞬时 502 采用 4 秒、8 秒的前两次退避。测试边界前后和失败写入不重放，保留鉴权与限流保护。 |
| 14 | [image_stream](../tests/test_image_stream.py) | 事件完整性 | 1 | 5 | 末尾少一个空行仍可能有完整成图。分别验证可恢复的完整 JSON、截断内容、预览、错误事件和坏图，不自动重复生成。 |
| 15 | [initiative_photo](../tests/test_initiative_photo.py) | 工具说明 | 1 | 10 | 自主选择和不重发规则在本轮工具说明中。核对原工具不受影响、可只聊天、没有强制生成或投递。 |
| 16 | [intention_progress](../tests/test_intention_progress.py) | 模拟对象 | 6 | 11 | 给鱼世界测试对象接入并行唤醒与承诺记录方法，覆盖新旧绑定、延迟确认和改主意。 |
| 17 | [mood_continuity](../tests/test_mood_continuity.py) | 模拟对象 | 4 | 9 | 恢复绑定校验后核对同一动作回执去重、新动作分离、隐私截止时间和写入失败回滚。 |
| 18 | [owner_reply_nudge](../tests/test_owner_reply_nudge.py) | 回执语义 | 1 | 20 | 旧的同文消息不能代表本次追问。确认新发送只执行一次，只有新回执才允许写入对应心情。 |
| 19 | [persona_native](../tests/test_persona_native.py) | 工具返回格式 | 4 | 28 | 超时、生成完成但下载失败、发送未确认已分别返回状态。核对生成和发送次数以及技术信息只对原会话可见。 |
| 20 | [persona_tuning](../tests/test_persona_tuning.py) | 工具返回格式 | 2 | 41 | 按请求超时、无可发图片和下载未完成的含义核对，避免把超时描述成确认未生成。 |
| 21 | [private_status_focus](../tests/test_private_status_focus.py) | 模拟数据 | 1 | 13 | 仅确认送达的同一人历史能支持重复询问。加入他人已确认和本人未送达的反例。 |
| 22 | [resident_choices](../tests/test_resident_choices.py) | 动作前提 | 2 | 18 | 施肥需要已核实的库存，行程变化后改道需要明确选择。覆盖无库存、不明改道被拦截，以及条件满足后只写一次。 |
| 23 | [self_direction](../tests/test_self_direction.py) | 模拟数据 | 1 | 8 | 区分本人确认过的真实发言、假设、草稿、他人与群聊。验证撤回对应记录后候选立即失效。 |
| 24 | [sleep_choice](../tests/test_sleep_choice.py) | 模拟对象 | 1 | 3 | 补齐当前心跳编号、绑定范围与忙碌预约，保留跨日闹钟和手动唤醒的验证。 |
| 25 | [slim_card](../tests/test_slim_card.py) | 记忆说明 | 1 | 1 | 核对按需工具中的默认可见性和跨会话授权要求，禁止把工具参数塞回常驻角色卡。 |
| 26 | [tinglan_dec26](../tests/test_tinglan_dec26.py) | 提示与授权 | 1 | 6 | 表情字段说明保留在稳定前缀，当前输入仍在末尾。另测备用话题必须明确获选才可替换。 |
| 27 | [topic_variety](../tests/test_topic_variety.py) | 行为预期 | 1 | 10 | 同题比较只是参考。核对允许联系时保留原文、要求安静时不发，两种情况都不重复请求。 |
| 28 | [universal_dialogue](../tests/test_universal_dialogue.py) | 模拟数据 | 1 | 11 | 群聊历史只接纳已确认发言，保留群成员归属、未送达草稿排除与私聊隔离。 |
| 29 | [vehicle_trade_followthrough](../tests/test_vehicle_trade_followthrough.py) | 模拟对象 | 5 | 8 | 接入与生产相同的并行唤醒和承诺记录方法，验证车辆交易、延迟确认、取消及失败不重放。 |

## 额外发现

- [鱼友穿搭](../tests/test_peer_outfits.py) 原来缺少独立执行入口，进程正常退出却没有运行 3 项检查。补上入口后核对了即时资料、同名身份和记忆隔离。
- [心跳上下文](../tests/test_heartbeat_world.py) 使用写死的模拟绑定值。改用共享夹具的实际绑定范围，保留过期、换绑及只读一次的断言。
- [遗忘范围与健康检查](../tests/test_tinglan_health_repairs.py) 增加临时数据库用例，分别验证疑问、转述、指代不明、按主题遗忘和同伴隔离。

## 复现

使用 Python 3.12，按仓库离线回归工作流准备框架与插件依赖。浏览器用例还需要 Playwright 和可通过 `chromium` 命令找到的本地浏览器。该用例使用本地模拟响应。

```sh
python scripts/run_tests.py test_world_growth_lifecycle.py test_direct_chat_and_drawing.py test_conversation_continuity.py
python scripts/run_tests.py --core
python scripts/run_tests.py
python -m unittest discover -s services/tinglan-board -p test_board.py
```

全量统计区分 unittest 与两个独立脚本。[鱼世界格式恢复](../tests/test_fish_world_generation.py) 和 [鱼世界事件衔接](../tests/test_fishworld_followthrough.py) 使用独立断言，成功时没有 unittest 计数。请同时检查退出状态和跳过项。

以上验证均为离线测试。未实际发送 QQ 消息、发起付费生成、执行游戏操作或更新线上服务。
