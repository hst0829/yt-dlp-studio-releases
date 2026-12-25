# yt-dlp 独立桌面版（Apple UI 风格）

基于 **Python 3.13 + pywebview（WebView2 原生窗口）** 的独立桌面应用：

- **零后台服务、零端口占用**：直接加载本地 `public/index.html`，通过 `js_api` 桥接调用 `yt-dlp.exe`。
- **关窗即退**：关闭桌面窗口时自动终止正在运行的子进程，不残留后台。
- **无黑框启动**：双击 `start.bat` 通过 `pythonw.exe` 直接弹出窗口。
- **Apple UI 规范**：毛玻璃导航栏、SF 系统字体、`tabular-nums` 等宽数字、分段控制器、iOS 拨动开关、浅/深色切换。

## 启动方式

### 正式版（安装 `Setup.exe` 后）
安装完成后，桌面和开始菜单会生成 **`yt-dlp Studio`** 快捷方式，安装目录下的主程序本身就是带图标的 **`yt-dlp Studio.exe`**。

### 开发源码目录（本地调试）
- 直接双击项目根目录的 **`yt-dlp Studio.lnk`**（带图标、无黑框启动），或运行备用脚本 `start.bat`。
- 或在终端运行：

```powershell
cd d:\antigravity\workspace\yt-dlp-gui
pythonw desktop_app.py
```

## 核心功能

- 粘贴视频链接一键**解析**封面、时长、UP主与可用格式列表
- **画质模式**：最高画质 MP4 / 1080p / 720p / 仅音频 MP3 / 自定义格式编号
- **保存目录**：默认系统「下载」文件夹（`Downloads`），自动记忆上次修改的路径
- **高级选项**：字幕下载、整个播放列表、浏览器 Cookie 登录态、代理地址
- **实时任务队列**：实时进度、速度、剩余时间，支持取消任务与查看日志
- **内核更新**：顶部一键执行 `yt-dlp -U`

> 注：`server.mjs` 仅保留作可选本地 Web 模式备用，默认启动路径不再监听任何端口。
