# 听澜逛贴吧

在 QQ 里对听澜说「去天文吧挑个感兴趣的帖子，看看楼里怎么说，把原帖也给我」。她可以自己选帖，读取楼主正文和页面上可见的文字回复，沿原帖继续阅读。图片以文字标记展示。

## 安装

1. 在 AstrBot 管理面板的插件管理中上传插件 ZIP。
2. 如果听澜的人格使用指定工具，在人格的工具列表中勾选 `tieba_forum` 和 `tieba_thread` 并保存。使用全部工具的人格会自动看到这两项。
3. 静态页面可直接阅读。动态页面会按需启动一个 Chromium 进程，读取后退出。插件会查找系统中的 Chromium 或 Chrome，也可以在 AstrBot 所在容器或虚拟环境中，用运行 AstrBot 的 Python 安装 Playwright 的浏览器。

```sh
python -m playwright install --with-deps --only-shell chromium
```

`tieba_forum` 接受吧名（如「天文」）或吧页链接。`tieba_thread` 接受数字帖子编号或原帖链接。有更多已载入条目时，工具会返回 `next_start`。页面提供下一页链接时，工具会返回 `next_page_url`。每次结果均标明来源。

插件以访客身份读取百度公开页面。它在网页要求验证、帖子不可用或连接失败时报告原因。安装包不需要百度账号或 API 密钥。

在 AstrBot 日志面板筛选插件 `astrbot_plugin_tieba_reader`。每次读取结束记一行，成功时显示吧名或帖子编号、读取方式、本次返回数量和耗时。读取失败或只取得正文时，警告日志会显示原因。
