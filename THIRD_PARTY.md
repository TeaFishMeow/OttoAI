# Windows 0.7.2 第三方组件

OttoAI 使用 PySide6 Essentials、Shiboken6 和 Qt 6.12.0。Qt 与 Python 绑定作为独立动态库随程序分发。解压目录内 `_internal/PySide6` 和 `_internal/shiboken6` 中的库可用同架构、接口兼容的版本替换；请先退出程序并备份原文件。可以从源码用同一套 Python、Qt 和打包工具重建应用。第三方组件沿用各自的许可证。

- Qt for Python 6.12.0，包括 PySide 和 Shiboken。[上游源码](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.0-src/)
- Qt 6.12.0 的 qtbase、qtsvg、qtimageformats、qttranslations。[上游源码](https://download.qt.io/archive/qt/6.12/6.12.0/submodules/) · [Qt 开源许可说明](https://www.qt.io/development/open-source-lgpl-obligations)
- Python 3.12.13、OpenSSL 3.5.7、PyWinRT 和 PyInstaller 启动程序。[Python](https://www.python.org/downloads/release/python-31213/) · [OpenSSL](https://github.com/openssl/openssl) · [PyWinRT](https://github.com/pywinrt/pywinrt) · [PyInstaller](https://github.com/pyinstaller/pyinstaller)
- Windows 运行库由 Microsoft 提供。Qt 的软件 OpenGL 渲染器基于 Mesa。[Mesa 许可](https://docs.mesa3d.org/license.html)

Windows 便携包根目录的 `licenses/` 包含 Qt、Qt for Python、Python、OpenSSL、WinRT 和 PyInstaller 的许可文本、上游第三方组件声明。该版本的 [Release](https://github.com/TeaFishMeow/OttoAI/releases/tag/v0.7.2) 同时提供上述 Qt 模块与绑定的对应源码归档。`constraints-windows.txt` 记录本次 Windows 构建的 Python 包版本。
