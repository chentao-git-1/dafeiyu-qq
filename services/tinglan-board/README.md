# 海湾手账

全城工价和私人账本登录页使用同一组网页文件。专属入口保存在主人电脑，文件含访问码，请勿放进站点目录、提交到 Git、写到日志或转发给他人。

在 Web 服务的私有运行环境中设置 `TINGLAN_DOMAIN`，值为 HTTPS 站点的域名，不含协议、端口和路径。不要从浏览器请求头推导可信来源。详见[部署配置](../../docs/SNAPSHOTS.md)。

## 数据和口径

- 全城工价取自[鱼的世界](https://yuyuworld.com/help/api#mcp)的 world_find 和[公开地图](https://api.yuyuworld.com/v1/public/map)。先按「打零工」取得总数，再逐个地区列出店铺。地区结果、门店编号或总数对不上时保留上次完整报价。岗位时段优先于店铺营业时间，时间按北京时区。绿点只判断能否做满一小时，无法预留名额。
- 试算采用一次 60 分钟整班。4 件全做完加 10 贝，未全做完按漏掉的件数每件扣 6 贝。小费和往返车费由使用者输入。实际工钱直接取结算记录，不再重复加奖。
- 私人账本从 2026-12-01 起用 world_history 的抛竿、收竿、海边到达、鲜鱼出售、下班、饵料采购和打窝回执更新。按结算日归账。用装有同种鱼的一笔交易计算单价，混合出货只保留合计。钓点是由最近 3 小时内的海边到达记录推定。鱼饵根据 5 分钟内匹配到的抛竿记录估价，海草不会计为上鱼。
- 窝料和鱼饵按 2026-12-24 12:28 潮信渔具牌价估算，单价写在 records.py 的 BAITS、CHUM。估算会受跨期库存影响。现金采购与耗用分列。两项合计只含打工实收和鲜鱼出货，不能用作钱包余额。
- 网页在访问时请求工价和账本，保留最近成功的快照。工价缓存 30 分钟，账本 5 分钟，刷新失败退避 2 分钟。页面隐藏时停止主动刷新。读取进程只允许 world_find、world_history 和公开地图，单进程每 62 秒至多发出 16 次 MCP 请求。

## 部署结构

- 独立服务目录 /opt/tinglan-board 下包含源码和 static/。tinglan-source.service 从 systemd LoadCredential 读取服务器既有的鱼世界配置，只向本机授权进程提供经过筛选的 JSON。数据放在 systemd 的 StateDirectory 内。HTTP 进程没有游戏凭据。
- tinglan-board.service 监听 127.0.0.1:18084。nginx-location.conf 插入现有 HTTPS 虚拟主机的 server 块内。Nginx 容器使用 host 网络，配置使用单文件挂载，修改时保留挂载文件的 inode。
- 访问码为随机生成的 32 字节，编码为无填充的 URL 安全 Base64。服务器仅在 /etc/tinglan-board/digest 保存访问码字符串的 SHA-256 十六进制摘要。入口通过 URL 片段传入，页面先清理片段，再用同源 POST 换取 Secure、HttpOnly、SameSite=Strict 的 7 日会话。退出或重启网页进程会让相应会话失效。
- 如需撤回专属链接，先在本机重新生成随机访问码并更新受保护的入口文件，再替换服务器摘要并重启 tinglan-board.service。不要修改鱼世界密钥。
- 部署前备份位于 /var/backups/tinglan-board/ 的时间戳子目录。撤下时先在当前 Nginx 配置中移除 BEGIN tinglan-board 至 END tinglan-board 的块，校验并平滑重载，随后停用这两个单元。保留其他站点后续修改及账本快照。

## 核验

在本目录执行以下命令，离线测试无需游戏账户。

~~~sh
python -B -m unittest -v
node --check static/board.js
~~~

上线后核对匿名的 api/prices 返回 200、api/ledger 返回 401。用本机专属入口核对出货、逐竿鱼获、工钱和饵料。退出后应再次返回 401。
