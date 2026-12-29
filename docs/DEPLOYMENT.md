# 部署说明

> 更新现有实例先查[版本快照说明](SNAPSHOTS.md)以及本机的项目现状和近期部署记录。下方初装示例及历史版本不代表当前实例。

本仓库是去除私人标识的源码快照。先在独立环境配置账号与权限，再启用主动消息和空间发布。

2026-11-06 的现有服务升级已完成，见 [部署证据](natural-wording-deployment-20261106.json)。该 Docker 服务只挂载持久化 data，独立核心安装在 `/AstrBot/data/site-packages/dafeiyu`，由 AstrBot 已有的 site-packages 导入路径加载；配套插件仍在 `/AstrBot/data/plugins`。没有重建镜像、更换账号或覆盖运行数据。下文的新安装示例与实际现有服务升级需要区分，已有服务不能直接运行拒绝覆盖的初装脚本。

## 身份映射

复制根目录 `identities.example.json` 到仓库外的私人位置，保留左侧示例号码，仅修改右侧的号码。

| 示例号码 | 用途 |
|---|---|
| 7000000001 | 主人 QQ |
| 7000000002 | 机器人 QQ |
| 7000000011、7000000012、7000000013、7000000014 | 有固定称呼或别名的亲友 |
| 7000000015、7000000016 | 历史测试联系人示例 |
| 7000000101、7000000102 | 开放群示例 |
| 7000000201、7000000202 | 其他机器人示例 |

脚本将身份映射应用到复制后的插件，不修改 Git 仓库里的源码，不写入凭据，也不覆盖已有插件目录。升级已有服务时应先备份并单独审查变更。

人格文本中的示例号码需按同一映射替换后，再导入 AstrBot 的人格管理界面。固定称呼可以按自己的关系修改；陌生人的昵称或正文自称不能赋予管理权限。

## 框架和插件

框架源码位于 `framework/`，版本为 4.29.1。按其 README 安装依赖并构建前端；编译后的管理面板没有重复提交。

安装外部插件：

```sh
python scripts/install_plugins.py --target /path/to/AstrBot/data/plugins --identities /private/path/identities.json
```

在本地管理界面配置 OneBot / NapCat、DeepSeek 以及实际使用的语音、画图、唱歌和空间账号。运行配置和会话数据由 AstrBot 在本地生成，本仓库没有这些数据。

## 私聊日记、回复去重与鱼世界状态

三个插件随安装脚本复制到 AstrBot 的插件目录。日记命令向主人私聊提供最新一篇、昨天或指定日期的记录。私聊回复去重使用独立的 SQLite 记录最近的回复。鱼世界状态插件每分钟只读一次，在普通对话中提供最近的位置与活动；五分钟心跳使用自己的观测。

- **日记生成**。Linux 宿主机使用一份 `scripts/diary/diary.py` 和同目录的两个 systemd 单元，每天北京时间 23:00 生成 `plugin_data/dafeiyu_life/diaries/YYYY-MM-DD.json`。查询和归档独立运行。已有这组单元的主机复用现有定时器。
- **生成器配置**。新装时将脚本放在 `/opt/dafeiyu-diary/diary.py`，两个单元放在 `/etc/systemd/system/`。创建权限为 `0600` 的 `/etc/dafeiyu-diary.env`，设置 `DIARY_OWNER_QQ` 为主人账号、`ASTRBOT_DATA` 为宿主机上的 AstrBot 数据目录。容器名默认 `dafeiyu-astrbot`，可通过 `ASTRBOT_CONTAINER` 修改。可选鱼世界凭据来自 `FISHWORLD_CONFIG` 指定的私有文件。下列模型模块就位后，新装时运行 `systemctl daemon-reload` 和 `systemctl enable --now dafeiyu-diary.timer`。
- **夜间模型**。把同一份 [tinglan_scheduled.py](../scripts/diary/tinglan_scheduled.py) 分别放在 `/opt/dafeiyu-diary/` 和 `/opt/dafeiyu-memory-digest/`，与日记和 [23:30 摘要](../services/dafeiyu-memory-digest/digest.py) 的入口脚本一起部署。两者复用 AstrBot 配置中各自的服务商、模型和密钥，主线路 `opendesign-deepseek-flash`，备用 `deepseek-direct-flash`。模型请求在写入前完成。只统计日志中的 `[scheduled-model]` 路由结果，任务没有素材或当天已有日记时可以不调用。
- **在线路由**。在默认配置中核实主模型和唯一备用。图片描述、长期记忆识图、上下文压缩、长期记忆插件、群聊判断与识图、表情识图和空间三项文字模型均指向主线路。对话状态中的 `model_routes_ready` 表示两个模型已绑定，陪伴状态中的 `initiative_review_model` 为空表示复核跟随会话。主对话统计不会包含所有后台请求。专用搜索、抓取和账户查询要分开核对。
- **状态注入**。在 AstrBot 数据目录创建 `world-context.json`，填写 `now_api`（HTTPS 状态地址）和 `key`。兼容路径为容器内的 `/etc/dafeiyu-world-notify/config.json`。这些私有配置、日记和回复历史均存放在仓库外。

## 基线行为

- 群聊仅实际 @ 机器人触发，回复引用原消息。
- 好友空间仍每天北京时间 9、15、21 点检查，自己的评论每 600 秒检查。
- 自动空间动态改为北京时间 21:30–22:30 的每日一篇晚间日记。
- 余额低于 1.00 元提醒主人，低于 0.70 元进入两位合规好友求助阶段，不再等待六小时。
- 开发代码包含确认送达统计、独立公开摘要拒绝和旧状态迁移。部署前按 `MIGRATION.md` 备份并核对实际加载版本，不能仅凭文档认定生产已升级。

### 导出诊断日志

将以下命令接在采集器写完原始 ZIP 之后，成功后再交付第二个文件。脚本会遮盖 NapCat WebUI 令牌、QQ 登录链接、终端打印的登录二维码和其他日志中重复出现的密钥，保留图片原始字节，并同步更新新版「日志清单.json」或旧版「打包清单.json」中的字节数、SHA-256 和遮盖计数。

```bash
python3 scripts/redact_log_bundle.py "听澜-诊断.zip" "听澜-诊断-已遮盖.zip"
```
