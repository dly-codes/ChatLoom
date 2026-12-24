# 聊知 · ChatLoom

> 面向 Windows 的本地微信聊天 AI 工作台：直接读取本机微信，发现群聊重点，追问原文上下文，把讨论整理成可回溯的知识。

[![License](https://img.shields.io/badge/license-Apache--2.0-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows-0078D4.svg)](#运行要求)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](#运行要求)
[![Demo](https://img.shields.io/badge/demo-built--in-6f9f7c.svg)](#快速体验)

ChatLoom 直接读取本机微信数据，不建立完整的聊天消息镜像。你可以选择一个或多个聊天，让 AI 总结、检索、追问，并从回答中的「查看原文」回到完整聊天上下文。

## 为什么使用 ChatLoom

- **本地优先**：微信原始数据库只读，聊天不会先导入 ChatLoom 的消息仓库。
- **分析可追溯**：AI 结论保留引用，可定位到原消息和前后上下文。
- **适合长期使用**：支持群聊看板、分析记忆、话题追踪和定时总结。
- **模型可选择**：支持 OpenAI 兼容接口，也可以配置本地模型服务。
- **隐私边界清晰**：只有你主动配置的模型服务会接收 AI 请求涉及的聊天内容。

## Demo

截图来自内置 Demo 模式，内容为人工构造的产品讨论、知识分享、热点与行情、闲聊和待办场景，不包含真实微信数据。

![ChatLoom Demo 聊天与 AI 分析工作台](assets/demo-chat.png)

真实微信读取与 AI 分析界面示例：

![ChatLoom 真实读取与 AI 分析示例](assets/demo-live.png)

## 功能

| 模块 | 能做什么 |
| --- | --- |
| 聊天阅读 | 自动检测账号，按微信顺序展示会话；30 秒刷新；查看图片、视频、引用和上下文 |
| AI 问答 | 多聊天选择、时间范围、Markdown、复制、全屏、历史恢复、改名和分析记忆 |
| 群聊看板 | 关注指定群，按群整理重点、知识线索、风险和待办 |
| 简报与追踪 | 汇总已有报告，查看未读内容，比较话题变化 |
| 定时任务 | 每日、每周、间隔或单次总结；支持预算、分段处理、暂停和继续分析 |
| 知识收藏 | 保存来源快照，添加标签和笔记，搜索后继续提问 |
| 用量监控 | 查看每轮请求、Token、耗时；模型设置支持自定义预算和连接测试 |

## 快速体验

### 普通电脑安装

项目支持构建Windows x64安装包，内含桌面端、Python后端及运行依赖。普通用户双击 `ChatLoom-Setup-<版本>-x64.exe` 安装后，从桌面或开始菜单打开「聊知 ChatLoom」，无需安装Python、Node.js或Conda。登录微信后即可连接；AI分析需在设置中配置模型服务。

构建命令与验证方法见 [Windows安装包说明](packaging/README.md)。安装包输出到 `release/windows/`，目前需自行构建，尚未提供公开下载地址。卸载默认保留个人数据。

已完成依赖安装和桌面端构建后，双击项目根目录的 **`启动ChatLoom.cmd`** 即可启动，无需输入命令行。也可以右键该文件，选择「发送到 → 桌面快捷方式」，以后从桌面启动。启动失败时窗口会保留错误信息，按任意键关闭。

### Demo 模式

不连接真实微信即可查看界面和人工构造的聊天：

```powershell
.\scripts\start.ps1 -Demo
```

AI 分析需要在设置中配置模型服务，调用可能产生费用。

### 真实微信

1. 登录受支持的 Windows 微信客户端。
2. 安装依赖并构建桌面端。
3. 启动 ChatLoom，客户端会自动检测并连接账号。

```powershell
.\scripts\setup.ps1
.\scripts\start.ps1
```

首次安装需要网络，依赖安装在项目独立的 `.venv` 中，不会修改已有 Conda 环境。也可以指定一个 64 位 Python 3.11+ 解释器作为基础：

```powershell
.\scripts\setup.ps1 -BasePython 'C:\path\to\python.exe'
```

## 运行要求

- Windows 64 位。
- 源码运行或构建安装包时另需Python 3.11+（64位）、Node.js 22.12+和npm；使用安装包无需安装这些开发环境。
- 微信 **4.1.12+**（验证于 4.1.15.13 / 4.2.0.13 / 4.2.0.53 / 4.2.1.11 / 4.2.1.52）
- 未登记或无法识别的微信版本也会尝试连接；实际读取失败时显示错误，版本未登记不代表无法连接。
- AI 功能需要支持工具调用和流式输出的 OpenAI 兼容 Chat Completions 服务，或本地兼容服务。

支持源码启动与Windows x64安装包，构建说明见 `packaging/README.md`。

## AI 设置

点击左下角「设置」：

- 在「模型与预算」填写 API 地址、模型名称和 API Key。
- 可以先点「测试连接」；测试只发送最小请求，不携带聊天内容，可能产生少量费用。
- 问答和看板的请求次数、Token 上限可手动修改；定时任务使用独立预算。
- 页面时间是默认参考范围；问题中明确给出时间时，以问题为准。
- 同一对话的追问会优先复用已有分析；询问最新进展时才读取新增消息。

## 数据与隐私

- 微信源数据库只读，读取过程会使用必要的临时解密缓存。
- 默认业务目录为 `%LOCALAPPDATA%\ChatLoom`，可通过 `CHATLOOM_DATA_DIR` 修改。
- API Key 使用当前 Windows 用户的 DPAPI 加密保存。
- AI 历史、报告、任务检查点和收藏属于本地个人数据，不是全库加密存储。
- 使用云端模型时，问题、允许范围内的聊天内容及相关历史会发送到你配置的服务商。
- ChatLoom 与微信、腾讯不存在官方关联；请只处理你有权访问的数据。

## 开源许可与致谢

ChatLoom 使用 [Apache License 2.0](LICENSE)。微信读取能力复用了 [wechatauto-replica](https://github.com/fanyuantaier/wechatauto-replica) 的相关实现，并进行了模块隔离与适配修改。

第三方代码、Skills 的来源、修改记录和许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 `third_party/`。分发源码或安装包时请一并保留适用的许可证和版权声明。

## 反馈与参与

欢迎通过 GitHub Issues 反馈：

- 请附微信版本、ChatLoom 版本和复现步骤。
- 不要提交真实聊天内容、账号路径、数据库文件或 API Key。
- 新版本适配需要提供可脱敏的诊断信息。
