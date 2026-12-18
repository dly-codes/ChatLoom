# 来源：本地已验证项目 wechat_ai/__init__.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""微信数据分析助手：模型、查询工具、技能和持久化对话。"""

import os

# 桌面端使用固定依赖，不让框架启动横幅和版本检查干扰本地通信。
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")
