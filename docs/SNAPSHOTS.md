# 陈听澜源码快照

2026-12-29 的源码从 `main` 的 `e7fdaaf` 分出，保存在 `snapshot/tinglan-2026-12-29`。注释标签 `tinglan-2026.12.29` 固定这一版源码。主线、服务器和运行数据均未随快照更新。

## 如何核对版本

在本仓库中查看标签说明和相对基点的改动。

```sh
git show --no-patch tinglan-2026.12.29
git diff --stat e7fdaaf tinglan-2026.12.29
```

| 组件 | 快照中的版本 |
| --- | --- |
| 核心 | 0.6.5 |
| 对话 | 0.11.75 |
| 陪伴 | 0.10.27 |
| 运行 | 0.4.18 |
| 鱼世界 | v0.2.19 |
| 绘图 | 0.1.28 |
| 表情 | 5.2.5.post7 |

快照包含核心、插件、后台任务、手记与海湾手账源码及离线回归。原快照有 29 组未通过，后续修复保存在独立分支 `fix/tinglan-regression-20261229`。参阅[逐组排查与复测记录](REGRESSION_20261229.md)。日期标签仍指向原快照，不要据此标签覆盖现有实例。

## 哪些资料单独保存

- 身份映射以 [示例文件](../identities.example.json) 为模板。真实映射、服务凭据、主机连接配置、私有入口、数据库、聊天和备份只放在受保护的环境中。
- 手记的 `cover.png` 是本机缓存。绘图参考图由部署者另行配置，见[鱼世界说明](FISH_WORLD.md)。头像回归使用合成图片。
- 手记读取器保留 `__BOUND_SESSION_SHA256__` 占位符。仅在私有部署副本中绑定。桌面端所需的固定主机指纹连接模块由部署者另行提供。
- 本机协作规则和交接页不随仓库分发。要恢复运行数据，需单独核验私有备份。

## 配置 Web 入口

`tinglan-room-web.service` 和 `tinglan-board.service` 需要在各自的私有运行环境中设置 `TINGLAN_DOMAIN`。只填 HTTPS 站点域名，例如 `room.example.org`。不要带协议、端口或路径。未设置时，两个服务的启动入口都会拒绝运行。保留原有凭据及请求来源校验。

本机手记设置页优先读取同名环境变量，其次读取 `services/tinglan-domain.local` 中的单行域名。没有可用域名时，账号设置成功后隐藏跳转链接。不要将这个文件复制到公开站点。

## 下一次提交前

按模块逐项暂存，检查未跟踪文件和暂存差异。在仓库根目录运行以下命令。

```sh
git status --short --branch --untracked-files=all
git diff --cached --check
python scripts/check_public_snapshot.py
gitleaks git --pre-commit --staged --redact
```

项目脚本检查索引中的私有路径、手记绑定占位符及已配置的本机域名。另用 Gitleaks 扫描新增密钥，再人工检查样例、地址和图片。不要把未脱敏的报告加入仓库。

按 [README](../README.md) 运行离线回归。推送前逐个检查本次新增的提交，明确指定目标分支和标签。后续修订另打新标签，保留旧快照以供比较。
