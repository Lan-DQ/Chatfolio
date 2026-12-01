# Chatfolio

在 Windows 上浏览自己的微信会话、维护聊天归档，并把追踪会话的增量整理成可追溯的日程。

- 会话列表区分群聊、私聊与订阅服务。支持搜索、标签、批量选中、头像、消息和附件预览。
- 普通归档默认累积更新，追踪按会话和日期落盘。两者共用 SQLite 索引。
- 日程有月历、截止提醒、待定和变更记录。可以手工编辑、读取消息依据或撤销变更。
- AI 分析支持 DeepSeek 官方 API、兼容接口，以及 WorkBuddy、TRAE、QoderCN 网页授权。默认同时处理三个不同会话，可在数据页调整。

运行包解压后双击 Chatfolio.exe。请参阅 [使用说明](./使用说明.md)。

## 软件更新

本仓库维护 Chatfolio 源码。已发行客户端通过原 WeChatExportPlus 仓库检测程序更新并加载插件目录。

工作台启动后会自动检查 GitHub 的正式版本。你也可以在「使用指南」里点「检查更新」。发现新版时，点底栏提示可前往发布页下载。

维护者发布新版时，先修改 [版本号](./workspace_updates.py) 中的 `APP_VERSION` 并重新构建，再到 [GitHub Releases](https://github.com/Lan-DQ/WeChatExportPlus/releases) 发布带 Windows 压缩包的公开正式版本。发布标签与程序版本保持一致，例如 `v3.2.2`。

## 从源码运行

在 Windows 安装 Python 3.12 和 requirements.txt 中的依赖，并准备原有微信读取组件及运行时。

~~~powershell
python -m pip install -r requirements.txt
npm ci --prefix scripts
python windows_app.py
~~~

运行固定用途的回归测试和构建 Windows 包。

~~~powershell
python -m pip install pytest pyinstaller
python -m pytest -q
python build_dist_plus.py --kernel "<包含 runtime、dll、resources 的目录>"
~~~

如果需要在构建包中支持 WorkBuddy、TRAE 和 QoderCN 网页授权，构建时需同时传入 `--ofm-runtime "<OFM 2.5.4 和 Node 运行组件目录>"`。

内核继承自 [WeChat-Export-Tool](https://github.com/Ray0612/WeChat-Export-Tool)。上游许可证见 [GPLv3](./LICENSE-upstream-GPLv3)。
