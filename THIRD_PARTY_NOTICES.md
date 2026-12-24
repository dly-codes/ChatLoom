# 第三方代码与来源声明

## wechatauto-replica

- 来源：https://github.com/fanyuantaier/wechatauto-replica
- 许可证：Apache License 2.0，完整副本见 `third_party/wechatauto-replica/LICENSE`。
- 上游基准提交：`51b39068c560ba62bfe604ff46bccfa13f3f09c9`。
- 实际迁入的是本地验证工作区的读取模块，并非该提交的未经修改副本。
- 上游基准与工作区之间的差异见 `local-workspace.patch`；逐文件来源哈希见 `SOURCE.json`。
- 复用范围：微信数据目录发现、密钥读取、数据库解密/WAL处理、账号/联系人/消息查询。
- ChatLoom 修改：隔离到微信4.x适配器目录，替换日志导入，保留原文件声明与算法。
- 本次审查源目录根部未发现 `NOTICE`；后续升级如引入NOTICE或额外声明，应随发行物保留。

`message_content.py` 来自本地验证工作区新增代码，非上游基准文件；迁入记录单独列在SOURCE.json。

本项目未迁入发送、UIA、OCR、朋友圈。AI模块、只读媒体及Skills按下方完整功能迁移清单保留各自来源与许可证。运行依赖的许可证需随锁文件与发行清单管理，本文件不替代这些依赖各自的许可证。

## 完整产品功能迁移

迁入本地已验证工作区的AI模块、工作台界面与只读媒体方法，逐文件来源及修改后哈希见 `third_party/functional-migration/SOURCE.json`。这不是声称全部代码均来自上游基准提交。媒体仅保留本机图片/视频方法闭包，移除GUI操作，不引入发送模块。AI Skills第三方许可证随 `backend/src/chatloom/ai/skills/upstream/` 保留。

React宿主通过显式消息契约承载完整已验证界面，后端改为直接读取版本网关，不建立聊天消息镜像。


## 分发方式

Windows独立后端使用PyInstaller构建，构建工具不作为应用运行依赖。安装包随附Python运行依赖的许可文本、Electron/Chromium许可文件、AI Skills来源以及本清单。FFmpeg独立程序由imageio-ffmpeg定位和调用，封装层BSD许可证不替代FFmpeg本身的GPL许可证；当前二进制来源、版本、哈希与GPL全文见 `third_party/ffmpeg/`，公开分发须落实相应版本的源码及构建信息提供要求。

许可证与来源声明以仓库文件提供，不要求在应用界面单独设置许可入口。分发源码或安装包时，应一并保留适用的许可证、版权、修改声明及上游 NOTICE（如有）；仅移除界面入口不改变这些义务。依赖和未来新增组件须按各自许可证核对，不能仅以本项目根目录的 Apache-2.0 代替全部第三方许可。
