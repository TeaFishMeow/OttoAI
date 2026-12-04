# 说的道理 OttoAI ♿️

**你的桌面 AI 轮椅，帮你说一切的道理。**

读论文时看不懂一个公式，写代码时遇到一段报错，看到视频里一闪而过的变化，都可以在原来的窗口里框出来问。OttoAI 常驻 Windows 托盘。截下来的图跟着鼠标走：放在画布空白处就开一个话题，放在已有回答上就从那里接着问。

[下载 Windows x64 便携版](https://github.com/TeaFishMeow/OttoAI/releases/latest) · [第一次使用](#第一次使用) · [从源码运行](#从源码运行)

![纸色画布中的一次讨论。左边的问题附着 attention 公式，中间分出 softmax 饱和与代码实现两条线，右边是各自的追问。](docs/media/attention-tree.png)

## 从一个根号问下去

论文里写着 `softmax(QKᵀ / √dₖ)`。你想问的只有那个根号。用浏览器聊天时，得截公式、切窗口、粘贴，再解释自己指的是哪一部分。用 OttoAI，在托盘开启**中键模式**，按住中键框出公式，放到画布上，圈住 `√dₖ`，点「解释一下这是什么」。原文就在半透明画布下面。

过了两段，文章又说 softmax 会“饱和”。把这一段截图放到刚才的回答上，问「这里的饱和跟那个根号有什么关系？」另一条思路可以直接从根节点分出去，留给「我的代码里 `dₖ` 取多少？」两条线分别保留自己的上下文。

<details>
<summary>看看一键整理这张画布的过程</summary>

![同一张画布执行整理，卡片移动到新位置，分叉仍然相连。](docs/media/arrange.gif)

图中问答是演示数据，画布和整理动画由 0.7.2 实际渲染。按 `Shift+L` 整理整张画布；按 `Ctrl+Shift+L` 会同时按分支结构调整卡片的显示大小。节点可以收成圆点、只留提示词、缩成卡片或完全展开。把鼠标停在圆点上能预览那一问。

</details>

## 屏幕上的另外三种问题

- **「它是从哪一帧开始变的？」** 按 `Ctrl+Alt+R` 框住动图，再按一次结束。把录屏放到「饱和」那一问上，在时间条找到最高的柱子突然升起的那一帧，圈出来问。程序默认最多取八帧交给模型，也会考虑你标过的帧。
- **「这一段有哪些词要先懂？」** 按 `Ctrl+Alt+E` 框住英文论文、哲学段落或文言文。模型先划出可能陌生的词，点一下看解释。划得太多就调高困惑阈值，漏词就调低。可以冻结这一块慢慢读，也可以跟随滚动。要深挖的词钉到画布，其余解释可以从历史里查。
- **「我的实现为什么不一样？」** 在 IDE 边上接入项目正在用的 Claude Code 或 Codex 终端。截下报错，发到那条会话，Agent 可以按自身权限查看项目文件。直接在终端问，画布也会同步。Agent 工作时能看进展、插话或排队；答完后过程收起，节点保留最终回答。

## 第一次使用

1. 在 [GitHub Releases](https://github.com/TeaFishMeow/OttoAI/releases/latest) 的 **Assets** 下载 `OttoAI-0.7.2-windows-x64.zip`。完整解压后，双击里面的 `ShuoDeDaoLi.exe`。旁边的 `_internal` 文件夹需要一起保留。
2. 程序启动在系统托盘。按 `Ctrl+Alt+W` 可打开或收起画布。第一次截图可用 `Ctrl+Alt+Q`；常用截图的话，右键托盘图标，勾选「中键模式」。四个全局快捷键都能在设置里换。
3. 本机已安装并登录 **Claude Code 或 Codex CLI** 时，程序会自动检测，可以沿用该 CLI 的登录状态。也可以在设置中填写 Anthropic 或 OpenAI 兼容服务的地址和密钥。没有可用服务时会进入演示模式，方便先试操作。

普通截图问答通过所选服务处理图片和文字。要使用已有项目的文件上下文，在画布工具栏的终端入口接入交互式 Agent 会话；Windows 的这个功能用 **psmux**。终端里的权限确认仍由你处理。

**升级**：从托盘退出旧版本，把新 ZIP 解压到新目录再启动。两版读取同一份用户数据，升级前可在程序退出后复制数据目录备份。0.7.2 通过 Releases 手动更新。

## 数据放在哪里

截图、录屏、问答和划线历史默认保存在 `%APPDATA%\ShuoDeDaoLi\`。托盘菜单可以打开数据目录。使用在线服务时，提问涉及的文字、图片或代表帧会发送给所选服务。通过设置保存的 API Key 保存在本机 `settings.json`；分享问题时请只贴必要的报错片段。

## 从源码运行

本项目在 Windows x64、Python 3.12 上构建和验收。在仓库根目录用 PowerShell 执行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c constraints-windows.txt -r requirements.txt
.\.venv\Scripts\python.exe -m sdd --canvas
```

双击 `run_windows.bat` 也可以创建运行环境。开发时将 `SDD_HOME` 设到单独的目录，就可以启动独立画布。运行测试：

```powershell
.\.venv\Scripts\python.exe -m pip install -c constraints-windows.txt pytest
.\.venv\Scripts\python.exe -m pytest -q tests
```

`build_windows.bat` 会运行测试并使用 PyInstaller 打包，输出在 `dist`。UI、终端解析、历史同步和排队测试使用临时数据和测试 Agent。涉及特定终端或平台的用例会按环境跳过。

## 反馈问题

请在 [Issues](https://github.com/TeaFishMeow/OttoAI/issues) 写明版本、Windows 版本、复现步骤、实际和预期效果。画布显示问题请附显示器缩放比例和主题；终端同步问题请附 CLI、psmux 版本及当时是否在回看历史。可以用 `ShuoDeDaoLi.exe --selfcheck` 检查截图、快捷键、OCR 和录屏，结果写入数据目录的 `selfcheck.txt`。

## 许可证

OttoAI 的项目代码（含 v0.7.2）采用 GNU 通用公共许可证第 3 版（`GPL-3.0-only`）。[许可证全文](LICENSE) · [第三方组件及其许可](THIRD_PARTY.md)
