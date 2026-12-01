# Chatfolio 插件宿主接口

Chatfolio 4 提供宿主接口 1。工作台插件可以在主窗口右栏打开。插件安装、停用、升级和卸载后，主窗口会同步更新工具入口。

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

## 在右栏运行自己的程序

使用 schema 4，插件目录登记 Windows EXE 和它的 SHA-256。Qt 负责右栏，插件进程自己处理输入和结果，可以单独发新版。完整示例见 [文本统计插件](../plugins/examples/text_counter.py)。

```json
{
  "schema": 4,
  "id": "example.tool",
  "name": "示例工具",
  "version": "1.0.0",
  "publisher": "Example",
  "description": "在工作台右栏运行。",
  "kind": "workspace-tool",
  "sha256": "<EXE 的 64 位小写十六进制 SHA-256>",
  "host_api": 1,
  "min_app_version": "4.0.0",
  "pages": ["chats", "data", "calendar"],
  "capabilities": []
}
```

用户在右栏点「启动插件」后，宿主校验文件再启动程序。程序以当前 Windows 用户身份运行。使用 UTF-8 JSON Lines 连接 stdin 和 stdout，每条消息写完立即刷新输出。诊断请写 stderr。单条消息最多 128 KiB。若用 PyInstaller 打包，使用 `--console --hide-console hide-early`，保留管道并隐藏控制台。

| 方向 | 类型 | 字段 |
| --- | --- | --- |
| 宿主 → 插件 | `hello` | `protocol` 为 `1`，附 `plugin_id` 和 `capabilities`。收到后发送首屏 `panel`。 |
| 插件 → 宿主 | `panel` | `controls` 最多 24 项，`actions` 最多 8 项。按钮包含 `id`、`label`，可选 `primary`。 |
| 宿主 → 插件 | `action` | 用户点按钮后返回 `id`、一次性 `event` 编号，以及当前表单 `values`。 |
| 插件 → 宿主 | `set` | `values` 更新现有 `text` 或 `progress` 输出。 |
| 插件 → 宿主 | `status` | `text` 显示运行状态，可选 `busy` 控制按钮可用性。 |
| 插件 → 宿主 | `request` | `id`、`method`、`event`，切页另传 `page`。宿主返回 `result`。 |
| 宿主 → 插件 | `result` | `id` 和 `ok`，按需附 `value` 或 `error`。 |
| 宿主 → 插件 | `shutdown` | 用户停止、停用或关闭主程序时发送。收到后结束插件进程。 |

控件包含 `id`、`kind` 和 `label`。`text` 和 `progress` 显示输出。`input`、`textarea`、`select`、`checkbox` 和 `file` 接收输入。`select` 用 `options` 声明 `{id,label}`，`file` 用 `mode` 指定 `open`、`save` 或 `directory`。除文件控件外，可以用 `value` 提供初始值。文件控件只使用用户亲自选中的路径。

- `navigate` 允许切换 `chats`、`data` 或 `calendar`。
- `context` 允许读取当前页面和会话标题。
- `file-picker` 允许使用文件控件。

`navigate` 和 `context` 必须使用右栏按钮刚触发的 `event`，单次事件只能授权一个请求。插件界面使用纯文本，宿主接口不提供聊天原文、账号凭据或写库操作。

## 在宿主中加入新面板类型

应用可以调用 `window.plugin_host.register_view(view_id, factory)`。工厂接收已验证的清单并返回一个 `QWidget`，宿主负责界面和实例的生命周期。此类清单的 `view` 对应注册 ID，且省略 `actions`。清单 ZIP 声明使用的视图和入口，视图实现随宿主交付。

从 4.1 起，AI 助手在主窗口直接打开。旧版使用的助手插件条目会保留在旧安装的数据和目录里，供 4.0 客户端使用。
