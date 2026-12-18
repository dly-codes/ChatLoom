# ChatLoom
- Python 3.11+，前端 React + TypeScript + Electron。
- 代码注释和说明使用中文，公开接口使用英文。
- 微信版本相关代码只能进入 backend/src/chatloom/adapters/wechat/。
- 应用通过读取端口直接查询微信；禁止建立聊天消息镜像或全局消息索引。标准化仅用于返回值；AI任务必要检查点和收藏按既有需求持久化。禁止前端、AI工具依赖原始表结构。保留原验证项目全部已验收需求，不擅自精简功能或更改交互。
- 不将密钥、真实聊天内容、临时数据库或个人账号路径提交到Git。
- 复用代码需保留来源、原声明与许可证，修改时更新第三方清单。
- 验证：.venv/Scripts/python.exe -m pytest；npm --prefix apps/desktop run build。
- 模拟验证不能替代真实微信集成验证，不得自动调用付费AI接口。
