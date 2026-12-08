<h1 align="center"><img src="assets/icon.png" width="48" height="48" align="middle" alt="" /> 说的道理 · OttoAI</h1>
<p align="center"><a href="README.en.md">English</a> · 中文</p>


<p align="center">你的桌面 AI 轮椅，帮你说一切的道理。♿️</p>

<p align="center">
  <a href="https://cdn.jsdelivr.net/gh/TeaFishMeow/OttoAI@bea167a492594200410d50b406cd85b8b6f6c1ef/docs/media/desktop-overlay.mp4">
    <picture>
      <source media="(prefers-reduced-motion: reduce)" srcset="docs/media/desktop-overlay.png" />
      <img src="docs/media/first-look.gif" alt="在 Edge 里框住散射曲线，把截图放到空白画布上，输入关于晚霞的问题并点击发送。Claude 的回答逐段出现在原文上方，按 Esc 回到文章。" width="100%" />
    </picture>
  </a>
  <br/>
  <a href="https://cdn.jsdelivr.net/gh/TeaFishMeow/OttoAI@bea167a492594200410d50b406cd85b8b6f6c1ef/docs/media/desktop-overlay.mp4"><b>▶ 看 29 秒实录 · 从框图提问到 Claude 回答</b></a>
  &nbsp;·&nbsp; <a href="docs/media/desktop-overlay.png">看悬浮时的截图</a>
</p>

<p align="center">
  在你正在用的 Windows 应用上展开一张半透明画布。框住看不懂的地方，把图放到哪条回答上，就从那里接着问。收起画布，继续读刚才那一行。
</p>

<p align="center">
  <a href="https://github.com/TeaFishMeow/OttoAI/releases/download/v0.7.2/OttoAI-0.7.2-windows-x64.zip"><b>↓ 下载 Windows x64 便携版 · v0.7.2</b></a>
  &nbsp;·&nbsp; <a href="https://github.com/TeaFishMeow/OttoAI/releases/tag/v0.8.0-rc.2">Windows 安装预览版 · 未签名</a>
  &nbsp;·&nbsp; <a href="#一分钟上手">一分钟上手</a>
  &nbsp;·&nbsp; <a href="#功能速览">功能速览</a>
  &nbsp;·&nbsp; <a href="#从源码运行">从源码运行</a>
</p>

---

## 功能速览

<table>
  <tr>
    <td width="33%" valign="top">
      <a href="#截图圈一笔就是问题"><img src="docs/media/capture-mark.png" alt="截图提问" /></a>
      <br/><b>截图提问</b>
      <br/><sub>中键框住，放下，圈一笔，点预设。</sub>
    </td>
    <td width="33%" valign="top">
      <a href="#放在哪就从哪问下去"><img src="docs/media/branch.png" alt="树形分支" /></a>
      <br/><b>树形分支</b>
      <br/><sub>截图放在哪条回答上，就从哪分叉。</sub>
    </td>
    <td width="33%" valign="top">
      <a href="#无限画布乱了按一下就排好"><img src="docs/media/desktop-overlay.png" alt="卡片浮在浏览器的地平线照片上，原文和散射曲线仍可见" /></a>
      <br/><b>悬浮画布</b>
      <br/><sub>路口是卡片，过道缩成圆点，一键整理。</sub>
    </td>
  </tr>
  <tr>
    <td width="33%" valign="top">
      <a href="#录屏问从哪一帧开始变的"><img src="docs/media/record-region.png" alt="OttoAI 在浏览器上框住正在运动的火星，红框下方显示录制计时" /></a>
      <br/><b>录屏提问</b>
      <br/><sub>动起来的东西录下来，圈出那一帧问。</sub>
    </td>
    <td width="33%" valign="top">
      <a href="#划线读屏不知道自己哪里不懂"><img src="docs/media/threshold.png" alt="划线读屏" /></a>
      <br/><b>划线读屏</b>
      <br/><sub>模型先划出难词，阈值决定划多少。</sub>
    </td>
    <td width="33%" valign="top">
      <a href="#本机-agent边写代码边截图问"><img src="docs/media/agent.png" alt="本机 Agent" /></a>
      <br/><b>本机 Agent</b>
      <br/><sub>报错截图丢给 Claude Code / Codex。</sub>
    </td>
  </tr>
</table>


---

## 截图，圈一笔就是问题

从托盘开启**中键模式**，按住中键框出公式。图会跟着鼠标走，点画布空白处就开启一个话题。也可以按 `Ctrl+Alt+Q` 框选。

读到 `softmax(QKᵀ / √dₖ)`，你只想问那个根号。在 `√dₖ` 上圈一笔，点「解释一下这是什么」，模型就能同时看到原式和圈的位置。预设可改，也可以自己打字。

<p align="center">
  <a href="docs/media/capture-mark.png"><img src="docs/media/capture-mark.png" alt="公式截图上用红线圈出了 √dₖ，下面是五个预设按钮" width="80%" /></a>
  <br/>
  <sub>在 <code>softmax(QKᵀ / √dₖ) V</code> 上圈出根号。下面是真实的预设按钮，预设可以在设置里改。</sub>
</p>

## 放在哪，就从哪问下去

过了两段，文章给出一张权重几乎全压在同一根柱子上的图。把它放到「softmax 饱和时会怎样？」那条回答上，目标亮起「从这里分叉」。上一问已经解释过饱和，下一问只需写「这张图里的权重已经饱和了吗？」

<p align="center">
  <a href="docs/media/branch-drop.gif"><img src="docs/media/branch-drop.gif" alt="截图从鼠标落到已有回答，新分支带上了这张图" width="90%" /></a>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/media/branch.png"><img src="docs/media/branch.png" alt="截图悬在「softmax 饱和时会怎样？」上，目标高亮，标签写着「从这里分叉」" /></a>
      <br/><sub>① 截图悬在已有回答上，目标高亮。右键或 Esc 取消。</sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/media/branch-draft.png"><img src="docs/media/branch-draft.png" alt="松手后生成子节点草稿，输入框里已填好追问" /></a>
      <br/><sub>② 松手生成子节点。新问题自动带着上一问的图和回答，只需打一句「这张图里的权重已经饱和了吗？」</sub>
    </td>
  </tr>
</table>

宣传片用同一篇文章走了两遍这个流程。两轮问答里，示范的浏览器聊天操作切了四次窗口，用画布，把第二张图放回原回答就接上了上文，两轮都在原窗口完成。

另一个念头，比如「我的代码里 `dₖ` 取多少？」，可以从根节点再分一支。每条线只带自己那一路的上下文，互不干扰。读完一篇文章，画布大概长这样：

<p align="center">
  <a href="docs/media/attention-tree.png"><img src="docs/media/attention-tree.png" alt="七个节点的 attention 讨论树：根问题附着公式截图，分出 softmax 饱和与代码实现两支，各自继续追问" width="90%" /></a>
  <br/>
  <sub>一篇 attention 文章读下来的七个节点：根问题附着公式，分出「softmax 饱和」和「代码里 dₖ 取多少」两支，各自再追问。</sub>
</p>

## 无限画布，乱了按一下就排好

节点一多，重要程度就不一样了。一路追问下去的链条中间那几问只是过道，分出好几支的那一问才是路口。自动整理时，分叉处可以保留卡片，长链中间的节点可以收成圆点。想一直看着某个公式，右键选「锁定形态」，下次整理会移动卡片，同时保留它的大小和展开状态。

乱了就按 `Shift+L`。主干像排版文字一样从左往右排，排满一行就换行，旁支挂在分叉点下面。

<p align="center">
  <a href="docs/media/arrange.gif"><img src="docs/media/arrange.gif" alt="一键整理动画：卡片移动到新位置，分叉关系保持相连" width="90%" /></a>
  <br/>
  <sub>真实的一键整理动画。卡片移到新位置，分叉一直连着。</sub>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/media/canvas-selection.png"><img src="docs/media/canvas-selection.png" alt="两个提示词条同时被选中，右侧圆点上悬浮预览答案" /></a>
      <br/><sub>圆点、只留提示词、卡片、完全展开，四种形态随时切换。<code>Ctrl</code> 点选或框选多个节点，可以一起拖动、整理、改形态。</sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/media/math.png"><img src="docs/media/math.png" alt="纸色主题下的回答：行内下标、块公式和代码原文" /></a>
      <br/><sub>回答可以显示行内下标、独立公式和代码。图中用纸色主题呈现同一段 Markdown。</sub>
    </td>
  </tr>
</table>

鼠标停在圆点上可以预览那一问，点开后它就地展开，周围的节点自动让开。右键拖动平移画布，箭头拉得越长，移动越快。

<details>
<summary><b>画布快捷键</b></summary>
<br/>

| 按键 | 作用 |
| --- | --- |
| `L` | 整理当前这棵树，选中多个节点时只整理选中的 |
| `Shift+L` | 整理整张画布 |
| `Ctrl+Shift+L` | 整理，同时按分支结构重设每个节点的显示大小 |
| `1` `2` `3` `4` `0` | 选中节点改为圆点 / 卡片 / 展开 / 只留提示词 / 自动 |
| `B` | 从选中节点分叉 |
| `F` | 看全图 |
| `Ctrl+Z` | 撤销圈画或撤销整理 |
| 右键拖动 | 平移画布 |
| 滚轮 | 缩放 |

</details>

## 录屏，问「从哪一帧开始变的？」

<p align="center">
  <a href="https://cdn.jsdelivr.net/gh/TeaFishMeow/OttoAI@bea167a492594200410d50b406cd85b8b6f6c1ef/docs/media/record-to-canvas.mp4"><img src="docs/media/record-region.png" alt="浏览器里的火星正在移动，OttoAI 的录制红框贴在星图四周，计时器在右下方" width="90%" /></a>
  <br/>
  <a href="https://cdn.jsdelivr.net/gh/TeaFishMeow/OttoAI@bea167a492594200410d50b406cd85b8b6f6c1ef/docs/media/record-to-canvas.mp4"><b>▶ 看 37 秒实录</b></a>　框住正在移动的火星，点「完成」，把视频放到空白画布。输入「火星为什么会折返？」并发送，Claude 的解释出现在星图上方。
</p>

截图截不下时间。文章里有一张动图：维度一点点变大，权重慢慢全挤到一根柱子上。想问「从哪一刻开始算饱和」，就录下来。

按 `Ctrl+Alt+R` 框住动图，松手开始录，再按一次结束。红框和控制条不会被录进去。录屏和截图一样跟着鼠标走，可以放在「饱和」那一问上，从那里分叉。在时间条上拖到柱子冲上去的那一刻，圈出来再问。

OttoAI 默认从一段录屏挑出**最多八张代表帧**，优先保留圈画过的帧，再挑首尾和画面变化明显的时刻，按时间顺序交给模型。

<p align="center">
  <a href="docs/media/recording.png"><img src="docs/media/recording.png" alt="录屏预览停在 3.00 秒，第 4 根柱子被圈出，下方是采样选出的八帧，红框是圈过的那一帧" width="90%" /></a>
  <br/>
  <sub>上：在 3.00 秒圈出冲到 0.77 的那根柱子。下：采样函数实际选出的八帧，红框是有圈画的那一帧。</sub>
</p>

## 划线读屏，不知道自己哪里不懂

按 `Ctrl+Alt+E` 框住一段，屏幕冻结，快模型先把**你可能看不懂的词**划出来。点一个词，先给一句话，详细解释结合上下文现场生成。

<p align="center">
  <a href="docs/media/reading.png"><img src="docs/media/reading.png" alt="在原文中点 logits，原位弹出解释，下面有「钉到画布」和「追问」" width="85%" /></a>
  <br/>
  <sub>点 <code>logits</code>：原位给出一句话和详细解释。要深挖就「钉到画布」（快捷键 <code>P</code>）或直接「追问」。</sub>
</p>

每个人不懂的词不一样。模型给每个词估一个「可能看不懂」的分数，**困惑阈值**决定显示到哪：划多了往右拖，漏了往左拖。分数一次算好，拖动只在本地筛选，不会重新请求模型。

<p align="center">
  <a href="docs/media/threshold.png"><img src="docs/media/threshold.png" alt="同一段文字，阈值 45% 时划出 dot product、logits、gradients 三个词，82% 时只留 logits" width="85%" /></a>
  <br/>
  <sub>同一段文字：阈值 45% 划出三个词，调到 82% 只留下 <code>logits</code>。</sub>
</p>

<p align="center">
  <a href="docs/media/classical-reading.png"><img src="docs/media/classical-reading.png" alt="《庖丁解牛》的正文里划出了多个词。点「肯綮」后，浮窗给出读音、句中含义和引申义，下方有钉到画布和追问按钮。" width="85%" /></a>
  <br/><sub>换到《庖丁解牛》，点「肯綮」，看这个词为什么会出现在「技经肯綮之未尝」里。</sub>
</p>

- **冻结 / 跟随**：冻结适合慢慢读一块，跟随模式下，滚动停稳后自动重新划线。
- **回看历史。** 查过的词留在划线历史里，可以按词、解释或日期找回。选一个词钉到画布，或者把整张历史截图放上去继续划词。
- **定位准**：用 Windows 自带的 OCR 在本地取得每个词的位置，划线贴在文字正下方。

## 本机 Agent，边写代码边截图问

画布能接上你本机正在运行的 **Claude Code** 或 **Codex** 终端会话，它们可以按各自的权限读写项目文件。

测试挂了，中键框住 IDE 里的报错，丢到对应的会话上，问一句「怎么修？」。Agent 去查文件、改代码、重跑测试，进展显示在当前节点里，结束后收起过程、留下最终回答。

<p align="center">
  <a href="docs/media/agent.png"><img src="docs/media/agent.png" alt="IDE 中的 attn-lab 项目，失败测试的截图被放到画布上的 Claude 会话节点，问「测试挂了，怎么修？」" width="95%" /></a>
  <br/>
  <sub>宣传片画面：IDE 左边是代码，下方是失败的 <code>pytest</code>，右上把报错截图发给 attn-lab 的 Claude 会话。</sub>
</p>

已经登录 Claude Code 或 Codex CLI，就能沿用本机登录状态。程序把截图和问题交给绑定的会话。遇到文件操作的权限确认，你在终端里决定是否允许。

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/media/terminal-sync.png"><img src="docs/media/terminal-sync.png" alt="左为终端里的一轮问答，右为画布自动同步出的节点，过程收为两步" /></a>
      <br/><b>终端里问，画布也同步。</b><sub>左边摘录了演示会话，右边是实际同步出的节点。即使你正在终端回看历史，画布也能从已绑定的 Agent 记录接收最终回答。</sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/media/agent-queue.png"><img src="docs/media/agent-queue.png" alt="Codex 正在运行，节点里显示进展和已插入的补充，旁边一个独立节点在排队" /></a>
      <br/><b>正在跑也能插话或排队。</b><sub>Agent 工作时可以看实时进展。<code>Ctrl+回车</code> 插入本轮补充，<code>回车</code> 排进下一轮，答完自动发送。</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/media/history.png"><img src="docs/media/history.png" alt="Agent 会话对话框：接入已有的 attention-lab，搜 softmax 命中第 3 轮" /></a>
      <br/><b>接入已有会话，补回历史。</b><sub>接上已经开着的会话，搜关键词找到起点，例如 softmax 命中第 3 轮，再把更早的几轮补回画布。</sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/media/side-question.png"><img src="docs/media/side-question.png" alt="从「把注意力缩放改好，再跑测试」那一轮旁问 logits 和概率差在哪里，虚线连到一次性叶子" /></a>
      <br/><b>顺便问一句，不打断主线。</b><sub>在输入框里写 <code>/btw</code>，或从任意一段本机 Claude / Codex 对话旁问。回答挂成虚线连着的一次性叶子，原会话照常运行。</sub>
    </td>
  </tr>
</table>

在画布上选中会话节点按 `T`，可以打开外部终端。Windows 的双向会话绑定使用 **psmux**，中途插话需要其支持 `send-paste`。只想旁问时，也可以直接从已保存的本机 Claude 或 Codex 对话发起，无需 tmux 或 psmux。每次旁问生成一个单独的叶子。

---

## 一分钟上手

当前公开稳定版是 **v0.7.2**，提供 Windows x64 便携 ZIP。

1. 在 [Releases](https://github.com/TeaFishMeow/OttoAI/releases/latest) 的 **Assets** 下载便携 ZIP，**完整解压**后双击 `ShuoDeDaoLi.exe`。旁边的 `_internal` 文件夹需要一起保留。
2. 程序启动后在系统托盘。右键托盘图标，勾选「**中键模式**」，之后在任何窗口按住中键拖动就能截图。
3. 选一个模型服务：
   - 本机已安装并登录 **Claude Code** 或 **Codex CLI**：程序会自动检测，沿用它的登录状态，什么都不用填，
   - 或者在设置里填写 **Anthropic** 或 **OpenAI 兼容服务**的地址和密钥，
   - 什么都没有时进入**演示模式**，可以先把操作试一遍。

| 全局快捷键 | 作用 |
| --- | --- |
| 中键拖动 | 截图（需在托盘开启中键模式） |
| `Ctrl+Alt+Q` | 截图提问 |
| `Ctrl+Alt+W` | 打开 / 收起画布 |
| `Ctrl+Alt+E` | 划线读屏 |
| `Ctrl+Alt+R` | 区域录屏，再按一次完成 |

四个快捷键都可以在设置里改。

> [!NOTE]
> **想试安装版？** [v0.8.0-rc.2 预览版](https://github.com/TeaFishMeow/OttoAI/releases/tag/v0.8.0-rc.2) 提供新的离线公式排版和画布文本选择。Windows x64 安装包和便携 ZIP 均未签名。请按该页的 SHA-256 校验说明核对下载，再从托盘退出旧版，运行安装包即可接续原有画布。

<details>
<summary><b>0.8.0 的升级方式（发布后适用）</b></summary>
<br/>

- 有稳定新版时，托盘会弹出提示，右键菜单最上面出现「升级到 x.y.z」。点一下，程序在后台下载并核对新版。
- 如果 Agent 正在回答、在等你确认，或者还有排队没发出的消息，升级会等它们结束。不想等就点「现在就升级」，已经送达的那一轮会在新版启动后接着收回答。
- 安装版静默覆盖安装。便携版会把新版解压到旧目录旁边的 `OttoAI-<版本>` 文件夹，旧目录原样保留。
- 下载的文件必须和 Release 里 `SHA256SUMS.txt` 的校验值一致，并且由同一签名者签名，否则不会安装。预发布版本不会推送。检查更新时只读取 GitHub 公开的 Release 信息。
- **0.7.2 没有升级功能**。0.8.0 发布后需要手动装一次：从托盘退出旧版，再运行安装包或解压新的便携版。两版读取同一份用户数据。

</details>

<sub>两段实录都从独立的空画布开始。在 Windows 上运行 OttoAI v0.7.2，蒙版不透明度为 24%。框选、输入和点击由自动化操作，指针和字幕标示操作位置。本机已登录的 Claude CLI 在点击发送后现场回答，视频保留实际等待时间。日落照片来自 NASA / Expedition 23（<a href="https://science.nasa.gov/earth/earth-observatory/sunset-from-the-international-space-station-44267/">ISS023-E-57948</a>）。火星轨迹使用项目宣传片里的简化轨道模拟。其余图解使用演示数据，代表帧与终端摘录另行排版。</sub>

## 数据与隐私

- 截图、录屏、问答和划线历史都保存在本机 `%APPDATA%\ShuoDeDaoLi\`，托盘菜单可以直接打开这个目录。升级和卸载都不会改动它。
- 使用在线服务时，提问涉及的文字、图片或录屏代表帧，以及划线读屏时框选的内容，会发送给你选的服务。划线定位用的 OCR 在本机完成。
- 在设置里填写的 API Key 保存在本机 `settings.json`。
- 绑定的 Agent 能按自身权限访问项目文件。它的权限确认仍由你在终端里处理。

## 从源码运行

本项目在 Windows x64、Python 3.12 上构建和验收。在仓库根目录用 PowerShell 执行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c constraints-windows.txt -r requirements.txt
.\.venv\Scripts\python.exe -m sdd --canvas
```

也可以双击 `run_windows.bat` 创建运行环境。开发时把 `SDD_HOME` 设到单独的目录，就能启动一张独立的画布。

<details>
<summary><b>测试与打包</b></summary>
<br/>

```powershell
.\.venv\Scripts\python.exe -m pip install -c constraints-windows.txt pytest
.\.venv\Scripts\python.exe -m pytest -q tests
```

`build_windows.bat` 会运行测试并打包便携版。装有 [Inno Setup 6.3+](https://jrsoftware.org/isinfo.php) 时同时生成安装包，产物和校验清单在 `release` 目录。UI、终端解析、历史同步和排队测试使用临时数据和测试 Agent，依赖特定终端或平台的用例会按环境跳过。

正式版本由 GitHub Actions 从版本标签自动构建、签名、自检后发布，流程见[发布说明](docs/RELEASING.md)，每版的改动见 [CHANGELOG](CHANGELOG.md)。

</details>

## 反馈问题

请在 [Issues](https://github.com/TeaFishMeow/OttoAI/issues) 写明版本、Windows 版本、复现步骤，以及实际效果和预期效果。

- 画布显示问题：请附显示器缩放比例和主题。
- 终端同步问题：请附 CLI 和 psmux 的版本，以及当时是否在回看历史。
- 运行 `ShuoDeDaoLi.exe --selfcheck` 可以检查截图、快捷键、OCR 和录屏，结果写入数据目录的 `selfcheck.txt`。

## 许可证

OttoAI 的项目代码（含 v0.7.2）采用 [GNU 通用公共许可证第 3 版（GPL-3.0-only）](LICENSE)。你可以自由使用、修改和再分发，分发修改版或二进制包时，需要同样以 GPLv3 提供对应源码。Windows 安装包和便携包用到的第三方组件及其许可见[第三方声明](THIRD_PARTY.md)。

---

<p align="center">
  <b>说的道理就是那把轮椅 ♿️ 你只管读，道理它替你说。</b>
  <br/><br/>
  觉得好用的话，请在右上角点个 ⭐ Star。
</p>
