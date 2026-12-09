# Windows 版第三方组件

OttoAI 自身以 GPL-3.0-only 发布，见 [LICENSE](LICENSE)。Windows 安装包和便携包还包含下列第三方组件，它们沿用各自的许可证。

OttoAI 使用 PySide6 Essentials、Shiboken6 和 Qt 6。Qt 与 Python 绑定作为独立动态库随程序分发。程序目录（安装版默认在 `%LOCALAPPDATA%\Programs\OttoAI`，便携版为解压目录）内 `_internal/PySide6` 和 `_internal/shiboken6` 中的库可用同架构、接口兼容的版本替换；请先退出程序并备份原文件。也可以从源码用同一套 Python、Qt 和打包工具重建应用。

- Qt for Python，包括 PySide 和 Shiboken。[上游源码](https://download.qt.io/official_releases/QtForPython/pyside6/)
- Qt 的 qtbase、qtsvg、qtimageformats、qttranslations。[上游源码](https://download.qt.io/official_releases/qt/) · [Qt 开源许可说明](https://www.qt.io/development/open-source-lgpl-obligations)
- Python、OpenSSL、PyWinRT 和 PyInstaller 启动程序。[Python](https://www.python.org/downloads/) · [OpenSSL](https://github.com/openssl/openssl) · [PyWinRT](https://github.com/pywinrt/pywinrt) · [PyInstaller](https://github.com/pyinstaller/pyinstaller)
- Windows 运行库由 Microsoft 提供。Qt 的软件 OpenGL 渲染器基于 Mesa。[Mesa 许可](https://docs.mesa3d.org/license.html)
- 离线公式排版使用 ZiaMath、ZiaFont 和 latex2mathml，随包提供 STIX Two Math 和 DejaVu Sans 字体。[ZiaMath](https://github.com/cdelker/ziamath) · [字体和解析器许可](installer/math-licenses)

程序目录里的 `licenses/` 包含上述组件的许可文本和上游第三方组件声明，`licenses/MANIFEST.txt` 列出这一版实际打包的组件与版本。每个版本的 [Release](https://github.com/TeaFishMeow/OttoAI/releases) 都附带：

- 本版本 OttoAI 的完整源码（`OttoAI-<版本>-source.tar.gz`）；
- 这一版所用 Qt 模块与 Qt for Python 的对应源码归档（`*-everywhere-src-*.tar.xz`）；
- 许可文本合集（`OttoAI-<版本>-licenses.zip`）。

`constraints-windows.txt` 记录 Windows 构建所用的 Python 包版本。
