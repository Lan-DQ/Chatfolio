# Chatfolio 插件宿主接口

Chatfolio 3.2.15 提供宿主接口 1。工作台插件可以在主窗口右栏打开。插件安装、停用、升级和卸载后，主窗口会同步更新工具入口。

- 从「插件工具」可以打开所有已启用的内嵌插件。页面声明会额外将插件加入对应页面的「本页工具」。
- 切换主页面、收起右栏或打开另一个插件会保留当前面板。停用、卸载和升级会卸载旧面板实例。
- 文本插件使用宿主提供的操作流程。现有 schema 1 文本插件也会在右栏打开。schema 2 仍用于独立 Windows 工具。

## 声明一个内嵌插件

本机导入包是一个 ZIP，根目录只包含 `wxp-plugin.json`。GitHub 插件目录可以为同一份 ZIP 提供发布资产名和 SHA-256。

```json
{
  "schema": 3,
  "id": "example.clean-lines",
  "name": "清理空行",
  "version": "1.0.0",
  "publisher": "Example",
  "description": "从粘贴的文本中去掉空白行。",
  "host_api": 1,
  "min_app_version": "3.2.15",
  "view": "text-actions",
  "pages": ["chats", "data", "calendar"],
  "actions": [
    {"id": "clean", "title": "去空行", "steps": [{"op": "trim-lines"}, {"op": "drop-empty"}]}
  ]
}
```

`pages` 可以为空，插件仍在全局工具菜单里出现。`host_api` 和 `min_app_version` 不匹配，或 `view` 未注册时，插件中心会标记需要新版 Chatfolio。

## 在宿主中加入新面板类型

应用可以调用 `window.plugin_host.register_view(view_id, factory)`。工厂接收已验证的清单并返回一个 `QWidget`，宿主负责界面和实例的生命周期。此类清单的 `view` 对应注册 ID，且省略 `actions`。群聊助手这类需要访问软件功能的视图，可以在此接口上接入主程序授权的操作。清单 ZIP 只声明使用的视图和入口，视图实现随宿主交付。
