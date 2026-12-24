# Windows安装包

普通用户只需Windows x64、已安装并登录的微信，以及所选AI服务的配置。安装包包含Electron、独立Python后端、AI技能、图片及媒体依赖，不需要另装Python、Node.js、npm或Conda。AI调用仍由用户主动发起。

## 构建

在Windows x64开发机准备Python 3.11+和Node.js 22.12+，从项目根目录执行：

```powershell
.\scripts\setup.ps1
.\.venv\Scripts\python.exe -m pip install -r requirements-build.lock.txt
.\scripts\build-windows.ps1
```

首次安装依赖及下载NSIS构建组件需要网络。Python运行依赖使用 `requirements.lock.txt`，构建工具使用 `requirements-build.lock.txt`，桌面依赖使用 `apps/desktop/package-lock.json`。仅测试未安装目录可运行：

```powershell
.\scripts\build-windows.ps1 -Target Directory
```

输出：

- `release/windows/ChatLoom-Setup-<版本>-x64.exe`：可发给普通用户的安装程序。
- `release/windows/win-unpacked/ChatLoom.exe`：包含全部资源的未安装目录，必须整体复制，不能只复制其中的exe。
- `build/windows/licenses/`：发布许可暂存目录。

仅桌面部分需要重建时可加 `-SkipBackend`，但变更Python代码、资源或依赖后必须重新冻结后端。

## 代码变更后发布新版

已发出的安装包不会随源码变化自动更新。修改代码后，需要重新构建并将新版安装包发给用户。在项目根目录执行完整打包：

```powershell
.\scripts\build-windows.ps1
```

如果只修改前端或Electron代码，且已有成功构建的后端产物，可以跳过后端冻结：

```powershell
.\scripts\build-windows.ps1 -SkipBackend
```

Python代码、后端资源或Python依赖发生变化时，必须使用完整打包。依赖清单发生变化后，先安装对应依赖再构建。正式发布前更新 `apps/desktop/package.json` 中的版本号，并同步 `package-lock.json`，避免不同版本的安装包使用相同文件名。

新版安装包位于 `release/windows/`。用户关闭助手后运行新版安装包进行覆盖安装，配置的数据目录保持不变；发布前仍需验证升级后设置、收藏和AI历史能够保留。当前没有自动更新机制。

## 验证

```powershell
node scripts/check-backend.cjs
node scripts/smoke-packaged.cjs
```

后端自检使用人工数据和模拟模型，检查Windows原生组件、SQLite、图片、FFmpeg、技能及引用。桌面测试通过安装版exe启动，设置仅含Windows系统目录的PATH，并使外部Python配置不可用；使用独立临时用户目录和Demo数据，不访问个人微信，也不调用付费AI。

这些检查不能代替干净Windows系统上的安装、卸载、升级与真实微信集成验证。建议在没有Python、Node.js和Conda的Windows虚拟机或备用电脑中验证，升级前后确认原AI历史、收藏和设置保留。

## 安装与数据

双击安装程序，完成后从桌面或开始菜单打开「聊知 ChatLoom」。启动时会自动运行随包后端，安装目录只放程序资源。业务数据保持在 `%LOCALAPPDATA%\ChatLoom`；配置 `CHATLOOM_DATA_DIR` 时使用指定目录。卸载默认保留个人数据，重新安装或升级继续使用原目录。

当前构建默认为未签名安装包，正式发布可配置electron-builder的代码签名证书；不在仓库中保存证书或签名密码。安装包保留Electron/Chromium许可，以及 `resources/licenses` 下的项目、Python依赖、FFmpeg和第三方源码声明。FFmpeg须遵守其自身许可证，公开分发前按同版本构建落实相应源码与构建信息提供要求。
