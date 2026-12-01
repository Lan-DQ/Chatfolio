# Chatfolio 4

把微信里的通知、资料和日程放进一个 Windows 工作台。群里消息太多时，打开右侧助手问一句。找到的答案可以点回原消息。

- **会话**可以浏览消息、找资料，也能按需要导出。
- **数据**可以追踪常用群，把新消息交给 AI 整理成日程。
- **日程**里有月历、待定和变更记录。想复核时随时可以打开原文。
- **插件中心**里可以装文本整理、格式转换和链接下载工具。

链接下载已实测 B 站公开视频和图文图片。抖音会受平台登录条件影响，快手适配还在验证。插件也能带自己的表单和操作，在 Chatfolio 右栏直接使用。

## 下载和更新

第一次安装可以选目录。已经用过 3.x 的，在「软件更新」里检查，按提示覆盖原安装。原来的日程、设置和插件会随安装保留。[下载 Windows 版](https://github.com/Lan-DQ/Chatfolio/releases/latest)

先从左下角「微信连接」连到自己的账号。要使用助手或自动分析，再到「AI 与接口」选一个第三方账号或 API。软件里的「使用指南」有每一步的操作方法。

## 开发

Windows 上使用 Python 3.12。在本仓库旁边放一份群聊助手源码 `Chatfolio-Chat-Assistant`。准备包含 `runtime`、`dll` 和 `resources` 的微信读取组件。第三方账号登录还需要用 `--ofm-runtime` 指定 OFM 运行时。

```powershell
python -m pip install -r requirements.txt
python -m pip install -e ../Chatfolio-Chat-Assistant
npm ci --prefix scripts
python windows_app.py
python -m pytest -q
python build_dist_plus.py --kernel "<内核组件目录>" --out dist/Chatfolio
python build_release_artifacts.py dist/Chatfolio --out dist
```

从 4.0 起，源码、正式更新和插件目录都在这里。3.x 会从原仓库收到一次过渡更新，升到 4.0 后自动改走这里。微信读取组件源自 WeChat Export Tool。[原发布仓库](https://github.com/Lan-DQ/WeChatExportPlus) · [插件接口](docs/plugin-host.md) · [上游项目](https://github.com/Ray0612/WeChat-Export-Tool) · [许可证](LICENSE-upstream-GPLv3)
