# 大肥鱼 QQ 机器人

听澜（全名陈听澜）是一个基于 AstrBot 4.29.1 和 NapCat / OneBot 的 QQ 角色机器人，在鱼世界生活，也会把自己的见闻聊给你听。

**协作与接手**　[版本快照与隐私边界](docs/SNAPSHOTS.md) · [部署说明](docs/DEPLOYMENT.md) · [架构](docs/ARCHITECTURE.md)

共享工作区另有本机协作规则 `AGENTS.md` 和 `docs/协作/` 下的项目现状、设计决策、开发任务及部署记录。这些记录仅供本机交接。

## 当前功能

- QQ 私聊和群内真实 @ 对话，按送达记录衔接上下文，支持语音、看图、画图和唱歌。
- 聊天时可自行选用 QQ 原生表情和自己的 Q 版收藏，可单发、配文字，或只说话。
- [鱼友网络](docs/CHAT_EXPERIENCE.md#鱼友网络)按鱼世界编号整理来往，可以在「听澜手记」查看关系图、好感度与按天变化。
- [QQ 私信关系](docs/CHAT_EXPERIENCE.md#qq-私信关系)按联系人独立记录好感、信任、亲密、熟悉和安全感，支持逐日查看变化。
- 在鱼世界观察身体状态、安排活动、记录约定，在有见闻时自主联系主人。
- 阅读、创作、积累相处记忆和表达偏好，按权限管理提醒、回访、好友申请及空间图文和评论。

历史版本及其当时的验证数字见 [上线记录](docs/CHANGELOG.md)。

## 架构目录

| 目录 | 内容 |
| --- | --- |
| src/dafeiyu/ | 对话、生活、记忆、主动联系与本地存储 |
| plugins/ | AstrBot 事件、工具及 QQ 接入 |
| framework/ | 随仓库提供的 AstrBot 上游代码 |
| persona/live.md | 听澜的人设卡和关系称呼 |
| scripts/、tests/ | 安装、离线测试和体验评测 |
| docs/ | [架构](docs/ARCHITECTURE.md)、[历史接手说明](docs/NEXT_STEPS.md)和[鱼世界](docs/FISH_WORLD.md) |

## 快速上手

1. 按 [AstrBot 安装说明](framework/README_zh.md)准备 4.29.1 运行环境，安装所选插件的依赖，并配置 NapCat 的 OneBot 连接。
2. 参考 [示例身份映射](identities.example.json)，把自己的映射保存到仓库外的私有文件中。
3. 对新目录运行 `python scripts/install_plugins.py --target /path/to/AstrBot/data/plugins --identities /private/identities.json`（如 OneBot 平台 ID 不是默认的 `dafeiyu-qq`，可附加 `--platform-id <你的平台ID>`）。核心安装到同一 AstrBot 根目录。已有实例按[更新与回退说明](docs/CHAT_EXPERIENCE.md)升级。
4. 在 AstrBot 管理页配置所需提供商、实际账号及白名单，按需启用插件。
5. 用相同映射替换 [人设卡](persona/live.md) 的示例号码，导入人设，从 AstrBot 根目录启动或重启进程。

### 配置项速查

| 配置 | 模块 | 默认值 | 推荐值 | 关闭或收紧后的效果 |
| --- | --- | --- | --- | --- |
| interim_min_expected_seconds | 统一对话 | 5 | 5 | -1 关闭过渡语，等于阈值也不发 |
| format_recovery_retries | 统一对话 | 1 | 1 | 0 恢复旧格式处理 |
| initiative_daily_soft_cap | 主动陪伴 | 0 | 0 | 默认不限每日次数，正数可设置上限 |
| initiative_min_gap_minutes | 主动陪伴 | 0 | 0 | 默认由听澜自己拿捏间隔，正数可设置最短分钟数 |
| balance_friend_help_enabled | 余额 | true | false | false 只提醒主人 |
| profanity_mode | 统一对话 | on | private_only | private_only 仅私聊可用粗口，off 全部收敛 |
| qzone_dm_followup_enabled | 主动陪伴 | true | false | false 保留公开回评，关闭留言私聊 |
| friend_auto_accept_mode | 好友管理 | all | allowlist_only | allowlist_only 只自动通过指定账号 |

## 测试命令

```sh
python scripts/run_tests.py --core
python scripts/run_tests.py test_persona_tuning.py
python scripts/run_tests.py
```

测试使用临时数据和假提供商。服务器上的只读报表和人工抽样方法见[体验评测](docs/CHAT_EXPERIENCE.md)。

## 许可

第三方代码沿用各目录的原始许可，自定义插件许可由仓库所有者另行确定。[第三方来源与版本](THIRD_PARTY.md)
