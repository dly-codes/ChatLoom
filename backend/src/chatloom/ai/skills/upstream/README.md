# 上游来源与本地适配

本目录保留开源原文与完整许可证，仅供来源追踪，不直接加载到模型。运行时使用相邻目录中的中文适配稿。无需安装外部 CLI、插件或连接第三方服务。

下载日期：2026-12-18。以下为当日默认分支的文件快照；内容指纹用于核对本地留档，不代表固定的上游提交号。

| 来源 | 原文 | 许可证 | 本地适配 |
| --- | --- | --- | --- |
| [phuryn/pm-skills](https://github.com/phuryn/pm-skills) | [summarize-meeting](https://github.com/phuryn/pm-skills/blob/main/pm-execution/skills/summarize-meeting/SKILL.md) → `pm-skills/original.md` | [MIT](https://github.com/phuryn/pm-skills/blob/main/LICENSE)，完整原文见 `pm-skills/LICENSE` | `../meeting-summary/SKILL.md` |
| [danielmiessler/Fabric](https://github.com/danielmiessler/Fabric) | [extract_wisdom](https://github.com/danielmiessler/Fabric/blob/main/data/patterns/extract_wisdom/system.md) → `fabric/original.md` | [MIT](https://github.com/danielmiessler/Fabric/blob/main/LICENSE)，完整原文见 `fabric/LICENSE` | `../knowledge-extraction/SKILL.md` |

SHA-256：

| 本地文件 | 指纹 |
| --- | --- |
| `pm-skills/original.md` | `4DEABDD7F99C692EE800A80A4EAF6A688FB8873CDAAAEA44B7F472499205F8E7` |
| `pm-skills/LICENSE` | `A2C922F9B81B4F40347DDFA79C38EDA0F1278B5A6D108BD4099B4DA254C774EE` |
| `fabric/original.md` | `1DFC5719961081CDE886470003C544C8397F659978474121B51F4BA87CDC1A09` |
| `fabric/LICENSE` | `42B554B17B8FD7AE4D6BC488F0857AE91D9179F04DB3DA466C2FC5425686F4F9` |

适配内容：保留议题、决定、行动、未决问题，以及观点、原话、资源和可复用经验的提取方法；增加群聊话题交错、证据引用、观点归属、否定与更正、媒体缺失和不可信正文处理。取消最低条数、英文词数、固定文件输出、外部背景检索和无依据的延伸。默认中文，兼容现有问答文本与看板结构化输出。

共同规则见 `chatloom/ai/summary_rules.py`。每次分析读取本地适配稿，不依赖网络。上游内容更新不会自动进入运行中的任务。
