<h1 align="center"><img src="assets/icon.png" width="48" height="48" align="middle" alt="" /> 说的道理 · OttoAI</h1>

<p align="center">English · <a href="README.md">中文</a></p>

<p align="center">Your desktop AI wheelchair, making every argument for you. ♿️</p>

<p align="center">
  <a href="https://cdn.jsdelivr.net/gh/TeaFishMeow/OttoAI@bea167a492594200410d50b406cd85b8b6f6c1ef/docs/media/desktop-overlay.mp4">
    <picture>
      <source media="(prefers-reduced-motion: reduce)" srcset="docs/media/desktop-overlay.png" />
      <img src="docs/media/first-look.gif" alt="Framing a scatter plot in Edge, dropping the screenshot onto an empty canvas, typing a question about the sunset and clicking send. Claude's answer appears paragraph by paragraph above the original text; press Esc to return to the article." width="100%" />
    </picture>
  </a>
  <br/>
  <a href="https://cdn.jsdelivr.net/gh/TeaFishMeow/OttoAI@bea167a492594200410d50b406cd85b8b6f6c1ef/docs/media/desktop-overlay.mp4"><b>▶ Watch the 29-second recording · From circling a figure to Claude's answer</b></a>
  &nbsp;·&nbsp; <a href="docs/media/desktop-overlay.png">See the overlay screenshot</a>
</p>

<p align="center">
  Spread a translucent canvas over the Windows app you're already using. Frame what you don't understand, drop the image onto any answer, and keep asking from there. Collapse the canvas and go back to the line you were reading.
</p>

<p align="center">
  <a href="https://github.com/TeaFishMeow/OttoAI/releases/download/v0.7.2/OttoAI-0.7.2-windows-x64.zip"><b>↓ Download Windows x64 portable · v0.7.2</b></a>
  &nbsp;·&nbsp; <a href="https://github.com/TeaFishMeow/OttoAI/releases/tag/v0.8.0-rc.1">Windows installer preview · unsigned</a>
  &nbsp;·&nbsp; <a href="#one-minute-quick-start">One-minute quick start</a>
  &nbsp;·&nbsp; <a href="#features-at-a-glance">Features at a glance</a>
  &nbsp;·&nbsp; <a href="#run-from-source">Run from source</a>
</p>

---

## Features at a glance

<table>
  <tr>
    <td width="33%" valign="top">
      <a href="#screenshot-a-circle-is-the-question"><img src="docs/media/capture-mark.png" alt="Screenshot question" /></a>
      <br/><b>Screenshot questions</b>
      <br/><sub>Frame with the middle button, drop, circle a stroke, pick a preset.</sub>
    </td>
    <td width="33%" valign="top">
      <a href="#ask-from-wherever-you-drop-it"><img src="docs/media/branch.png" alt="Tree branching" /></a>
      <br/><b>Tree branching</b>
      <br/><sub>Drop a screenshot on an answer and branch from there.</sub>
    </td>
    <td width="33%" valign="top">
      <a href="#infinite-canvas-one-key-tidies-the-mess"><img src="docs/media/desktop-overlay.png" alt="Cards floating over a browser photo of the horizon, with the article text and scatter plot still visible" /></a>
      <br/><b>Floating canvas</b>
      <br/><sub>Junctions stay cards, corridors collapse to dots, tidy with one key.</sub>
    </td>
  </tr>
  <tr>
    <td width="33%" valign="top">
      <a href="#record-ask-which-frame-did-it-change-at"><img src="docs/media/record-region.png" alt="OttoAI framing a moving Mars in the browser; a recording timer shows below the red frame" /></a>
      <br/><b>Record and ask</b>
      <br/><sub>Record what moves, circle that frame, ask.</sub>
    </td>
    <td width="33%" valign="top">
      <a href="#highlight-to-read-when-you-dont-know-what-you-dont-know"><img src="docs/media/threshold.png" alt="Highlight to read" /></a>
      <br/><b>Highlight to read</b>
      <br/><sub>The model underlines hard words first; the threshold decides how many.</sub>
    </td>
    <td width="33%" valign="top">
      <a href="#local-agent-screenshot-while-writing-code"><img src="docs/media/agent.png" alt="Local Agent" /></a>
      <br/><b>Local Agent</b>
      <br/><sub>Drop error screenshots into Claude Code / Codex.</sub>
    </td>
  </tr>
</table>


---

## Screenshot: a circle is the question

Enable **middle-button mode** from the tray, then hold the middle button to frame the formula. The image follows the mouse; click an empty spot on the canvas to start a topic. You can also press `Ctrl+Alt+Q` to select a region.

Reading `softmax(QKᵀ / √dₖ)`, you only want to ask about the square root. Circle `√dₖ`, click “Explain what this is”, and the model sees both the original formula and where you circled. Presets are editable, and you can type your own question.

<p align="center">
  <a href="docs/media/capture-mark.png"><img src="docs/media/capture-mark.png" alt="The square root circled in red on a formula screenshot, with five preset buttons below" width="80%" /></a>
  <br/>
  <sub>Circling the square root in <code>softmax(QKᵀ / √dₖ) V</code>. Below are the real preset buttons; presets can be changed in settings.</sub>
</p>

## Ask from wherever you drop it

Two paragraphs later, the article shows a chart where almost all the weight is piled on one bar. Drop it onto the answer “What happens when softmax saturates?” and the target lights up with “Branch from here”. The previous question already explained saturation, so the next one only needs “Are the weights in this chart saturated?”

<p align="center">
  <a href="docs/media/branch-drop.gif"><img src="docs/media/branch-drop.gif" alt="A screenshot falling from the mouse onto an existing answer; the new branch carries the image" width="90%" /></a>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/media/branch.png"><img src="docs/media/branch.png" alt="The screenshot hovers over “What happens when softmax saturates?”, the target is highlighted, and a label reads “Branch from here”" /></a>
      <br/><sub>① The screenshot hovers over an existing answer and the target is highlighted. Right-click or Esc to cancel.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/media/branch-draft.png"><img src="docs/media/branch-draft.png" alt="After release a child-node draft is created, with the follow-up already in the input box" /></a>
      <br/><sub>② Release to create the child node. The new question automatically carries the previous question's image and answer; you just type “Are the weights in this chart saturated?”</sub>
    </td>
  </tr>
</table>

The promo video runs through this flow twice with the same article. Across the two rounds, the demo's browser chat switched windows four times; with the canvas, dropping the second image back onto the original answer carries the context forward, and both rounds finish in the original window.

Another thread, say “What value does `dₖ` take in my code?”, can branch again from the root node. Each line carries only its own path's context; they don't interfere. After reading one article, the canvas looks roughly like this:

<p align="center">
  <a href="docs/media/attention-tree.png"><img src="docs/media/attention-tree.png" alt="A seven-node attention discussion tree: the root question has a formula screenshot attached and splits into softmax saturation and code implementation, each followed up further" width="90%" /></a>
  <br/>
  <sub>Seven nodes from reading one attention article: the root question with the formula attached, splitting into “softmax saturation” and “what dₖ is in the code”, each followed up further.</sub>
</p>

## Infinite canvas: one key tidies the mess

Once there are many nodes, they stop being equally important. The middle questions of a single follow-up chain are just corridors; the one that splits into several branches is a junction. When auto-arranging, forks can stay as cards while mid-chain nodes on long chains can collapse into dots. To keep watching a formula, right-click and choose “Lock shape”: the next tidy moves the card but keeps its size and expanded state.

When it's a mess, press `Shift+L`. The main trunk flows left to right like typeset text, wrapping when a line fills, and side branches hang below their fork point.

<p align="center">
  <a href="docs/media/arrange.gif"><img src="docs/media/arrange.gif" alt="One-key tidy animation: cards move to new positions while fork relationships stay connected" width="90%" /></a>
  <br/>
  <sub>The real one-key tidy animation. Cards move to new positions; forks stay connected.</sub>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/media/canvas-selection.png"><img src="docs/media/canvas-selection.png" alt="Two prompt bars selected at once, with a hover preview of the answer on the dot to the right" /></a>
      <br/><sub>Dots, prompt-only, cards and fully expanded: switch among the four shapes at any time. <code>Ctrl</code>-click or marquee-select several nodes to drag, tidy or reshape them together.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/media/math.png"><img src="docs/media/math.png" alt="An answer in the paper theme: inline subscripts, a display formula and code text" /></a>
      <br/><sub>Answers can show inline subscripts, display formulas and code. The figure shows the same Markdown in the paper theme.</sub>
    </td>
  </tr>
</table>

Hovering a dot previews that question; click it and it expands in place while neighboring nodes make room. Right-drag pans the canvas; the longer you pull the arrow, the faster it moves.

<details>
<summary><b>Canvas shortcuts</b></summary>
<br/>

| Key | Action |
| --- | --- |
| `L` | Tidy the current tree; with multiple nodes selected, tidy only those |
| `Shift+L` | Tidy the whole canvas |
| `Ctrl+Shift+L` | Tidy and reset each node's display size by branch structure |
| `1` `2` `3` `4` `0` | Set selected nodes to dot / card / expanded / prompt-only / auto |
| `B` | Branch from the selected node |
| `F` | Fit the whole graph |
| `Ctrl+Z` | Undo a circle or undo a tidy |
| Right-drag | Pan the canvas |
| Wheel | Zoom |

</details>

## Record: ask “which frame did it change at?”

<p align="center">
  <a href="https://cdn.jsdelivr.net/gh/TeaFishMeow/OttoAI@bea167a492594200410d50b406cd85b8b6f6c1ef/docs/media/record-to-canvas.mp4"><img src="docs/media/record-region.png" alt="Mars moving in the browser, OttoAI's red recording frame around the star map, the timer at bottom right" width="90%" /></a>
  <br/>
  <a href="https://cdn.jsdelivr.net/gh/TeaFishMeow/OttoAI@bea167a492594200410d50b406cd85b8b6f6c1ef/docs/media/record-to-canvas.mp4"><b>▶ Watch the 37-second recording</b></a>　Frame the moving Mars, click “Done”, and drop the video onto an empty canvas. Type “Why does Mars turn back?” and send; Claude's explanation appears above the star map.
</p>

A screenshot can't capture time. The article has an animated chart: the dimension grows and the weight slowly piles onto one bar. To ask “when does it start counting as saturated”, record it.

Press `Ctrl+Alt+R` to frame the animation; release to start recording, press again to stop. The red frame and control bar are not recorded. Like screenshots, the recording follows the mouse, so it can be dropped onto the “saturation” question and branch from there. Drag the timeline to the moment the bar shoots up, circle it and ask.

By default OttoAI picks **at most eight representative frames** from a recording, keeping circled frames first, then choosing the first/last frames and moments with obvious visual change, and hands them to the model in time order.

<p align="center">
  <a href="docs/media/recording.png"><img src="docs/media/recording.png" alt="The recording preview paused at 3.00 s with the 4th bar circled, the eight sampled frames below, and the circled frame outlined in red" width="90%" /></a>
  <br/>
  <sub>Top: circling the bar that shoots up to 0.77 at 3.00 s. Bottom: the eight frames the sampling function actually chose; the red frame is the circled one.</sub>
</p>

## Highlight to read: when you don't know what you don't know

Press `Ctrl+Alt+E` to frame a passage; the screen freezes and a fast model first underlines the **words you may not understand**. Click a word for a one-line gloss; the detailed explanation is generated on the spot with the surrounding context.

<p align="center">
  <a href="docs/media/reading.png"><img src="docs/media/reading.png" alt="Clicking logits in the original text pops up an explanation in place, with “Pin to canvas” and “Follow up” below" width="85%" /></a>
  <br/>
  <sub>Click <code>logits</code>: a one-line gloss and a detailed explanation in place. To go deeper, “Pin to canvas” (shortcut <code>P</code>) or “Follow up” directly.</sub>
</p>

Everyone is stumped by different words. The model scores each word for “likely confusing”, and the **confusion threshold** decides how far to show: drag right if too much is underlined, left if something is missed. Scores are computed once; dragging only filters locally and never re-requests the model.

<p align="center">
  <a href="docs/media/threshold.png"><img src="docs/media/threshold.png" alt="The same passage: at a 45% threshold dot product, logits and gradients are underlined; at 82% only logits remains" width="85%" /></a>
  <br/>
  <sub>The same passage: at a 45% threshold three words are underlined; at 82% only <code>logits</code> remains.</sub>
</p>

<p align="center">
  <a href="docs/media/classical-reading.png"><img src="docs/media/classical-reading.png" alt="Several words underlined in the text of “Cook Ding Carves an Ox”. Clicking 「肯綮」 shows a popover with pronunciation, meaning in the sentence and extended meaning, plus pin and follow-up buttons." width="85%" /></a>
  <br/><sub>Switching to 《庖丁解牛》, click 「肯綮」 to see why the word appears in 「技经肯綮之未尝」.</sub>
</p>

- **Freeze / Follow**: freeze suits reading one block slowly; in follow mode, underlining re-runs once scrolling settles.
- **History.** Words you looked up stay in the highlight history, searchable by word, explanation or date. Pick a word to pin to the canvas, or drop the whole history screenshot onto it to keep highlighting.
- **Accurate placement**: Windows' built-in OCR locates every word locally, so underlines sit right under the text.

## Local Agent: screenshot while writing code

The canvas can connect to **Claude Code** or **Codex** terminal sessions already running on your machine; they can read and write project files within their own permissions.

A test fails: frame the error in the IDE with the middle button, drop it onto the matching session, and ask “How do I fix this?”. The agent reads files, edits code and reruns tests; progress shows in the current node, and when it finishes the process collapses to leave the final answer.

<p align="center">
  <a href="docs/media/agent.png"><img src="docs/media/agent.png" alt="The attn-lab project in an IDE: a screenshot of a failing test is dropped onto a Claude session node on the canvas, asking “The test failed, how do I fix it?”" width="95%" /></a>
  <br/>
  <sub>Promo frame: code on the left of the IDE, a failing <code>pytest</code> below, and the error screenshot sent to the attn-lab Claude session at top right.</sub>
</p>

If you're already logged in to Claude Code or Codex CLI, OttoAI reuses the local login. It hands the screenshot and question to the bound session. When a file operation needs approval, you decide in the terminal whether to allow it.

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/media/terminal-sync.png"><img src="docs/media/terminal-sync.png" alt="Left: a Q&A round in the terminal. Right: the node the canvas synced automatically, with the process collapsed to two steps" /></a>
      <br/><b>Ask in the terminal; the canvas syncs.</b><sub>Left is an excerpt of the demo session, right the node actually synced. Even while you're reviewing history in the terminal, the canvas can receive final answers from the bound agent's records.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/media/agent-queue.png"><img src="docs/media/agent-queue.png" alt="Codex running, with progress and an injected addition shown in the node, and a separate node queued beside it" /></a>
      <br/><b>Interject or queue while it runs.</b><sub>Watch live progress while the agent works. <code>Ctrl+Enter</code> injects into the current round, <code>Enter</code> queues for the next round, sent automatically when the answer finishes.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/media/history.png"><img src="docs/media/history.png" alt="Agent session dialog: attaching to an existing attention-lab session, searching softmax hits round 3" /></a>
      <br/><b>Attach to an existing session and backfill history.</b><sub>Connect to a session that's already open, search a keyword to find the starting point (e.g. softmax hits round 3), and bring earlier rounds back onto the canvas.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/media/side-question.png"><img src="docs/media/side-question.png" alt="Asking where logits and probabilities differ beside the “fix attention scaling, then rerun tests” round, with a dashed line to a one-shot leaf" /></a>
      <br/><b>Ask in passing without interrupting.</b><sub>Type <code>/btw</code> in the input box, or ask beside any local Claude / Codex exchange. The answer hangs as a one-shot leaf connected by a dashed line while the original session keeps running.</sub>
    </td>
  </tr>
</table>

Select a session node on the canvas and press `T` to open an external terminal. On Windows, two-way session binding uses **psmux**, and interjecting mid-run requires its `send-paste` support. For side questions only, you can also start directly from a saved local Claude or Codex conversation, no tmux or psmux needed. Each side question creates a separate leaf.

---

## One-minute quick start

The current public stable release is **v0.7.2**, shipped as a Windows x64 portable ZIP.

1. Download the portable ZIP from **Assets** on [Releases](https://github.com/TeaFishMeow/OttoAI/releases/latest), **extract it fully**, then double-click `ShuoDeDaoLi.exe`. Keep the `_internal` folder next to it.
2. After launch the app sits in the system tray. Right-click the tray icon and check **Middle-button mode**; then hold the middle button and drag in any window to take a screenshot.
3. Pick a model service:
   - **Claude Code** or **Codex CLI** installed and logged in locally: detected automatically, its login is reused, nothing to fill in,
   - or enter the endpoint and key for **Anthropic** or an **OpenAI-compatible service** in settings,
   - with none of these you enter **demo mode** to try the controls first.

| Global shortcut | Action |
| Middle-button drag | Screenshot (requires middle-button mode from the tray) |
| `Ctrl+Alt+Q` | Screenshot and ask |
| `Ctrl+Alt+W` | Open / collapse the canvas |
| `Ctrl+Alt+E` | Highlight to read |
| `Ctrl+Alt+R` | Record a region; press again to finish |

All four shortcuts can be changed in settings.

> [!NOTE]
> **Want to try the installer?** The [v0.8.0-rc.1 preview](https://github.com/TeaFishMeow/OttoAI/releases/tag/v0.8.0-rc.1) offers a Windows x64 installer with the wheelchair logo and a portable ZIP. Both are unsigned. Verify your download against the SHA-256 instructions on that page, quit 0.7.2 from the tray, then run the installer to continue with your existing canvas.

<details>
<summary><b>How upgrading works in 0.8.0 (applies after release)</b></summary>
<br/>

- When a stable release exists, the tray shows a notice and “Upgrade to x.y.z” appears at the top of the right-click menu. Click it and the app downloads and verifies the new version in the background.
- If an agent is answering, waiting for your confirmation, or messages are queued, the upgrade waits for them to finish. To skip the wait, click “Upgrade now”; the round already delivered continues receiving its answer after the new version starts.
- The installer overwrites silently. The portable build extracts the new version into an `OttoAI-<version>` folder beside the old one, leaving the old directory untouched.
- The downloaded file must match the checksum in the release's `SHA256SUMS.txt` and be signed by the same signer, or it won't install. Pre-releases are never pushed. Update checks read only GitHub's public release information.
- **0.7.2 has no upgrade feature.** After 0.8.0 ships you install once manually: quit the old version from the tray, then run the installer or extract the new portable build. Both versions read the same user data.

</details>

<sub>Both recordings start from a separate empty canvas. OttoAI v0.7.2 on Windows, mask opacity 24%. Framing, typing and clicks are automated; the pointer and captions indicate where the action happens. A locally logged-in Claude CLI answers live after Send is clicked, and the video keeps the real waiting time. Sunset photo from NASA / Expedition 23 (<a href="https://science.nasa.gov/earth/earth-observatory/sunset-from-the-international-space-station-44267/">ISS023-E-57948</a>). The Mars trajectory uses the simplified orbital simulation from the project's promo video. Other figures use demo data; representative frames and terminal excerpts are laid out separately.</sub>

## Data and privacy

- Screenshots, recordings, Q&A and highlight history are stored locally in `%APPDATA%\ShuoDeDaoLi\`; the tray menu opens it directly. Upgrades and uninstalls never touch it.
- With an online service, the text and images involved in your question, or the representative frames from a recording, plus the region selected for highlight-to-read, are sent to the service you chose. The OCR used to place underlines runs locally.
- API keys entered in settings are stored locally in `settings.json`.
- A bound agent can access project files within its own permissions. Its approval prompts are still handled by you in the terminal.

## Run from source

The project is built and accepted on Windows x64 with Python 3.12. From the repository root in PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c constraints-windows.txt -r requirements.txt
.\.venv\Scripts\python.exe -m sdd --canvas
```

You can also double-click `run_windows.bat` to create the environment. During development, point `SDD_HOME` at a separate directory to launch an independent canvas.

<details>
<summary><b>Tests and packaging</b></summary>
<br/>

```powershell
.\.venv\Scripts\python.exe -m pip install -c constraints-windows.txt pytest
.\.venv\Scripts\python.exe -m pytest -q tests
```

`build_windows.bat` runs the tests and packages the portable build. With [Inno Setup 6.3+](https://jrsoftware.org/isinfo.php) installed it also builds the installer; artifacts and the checksum manifest are in `release`. UI, terminal parsing, history sync and queue tests use temporary data and test agents; cases that depend on a specific terminal or platform are skipped per environment.

Official releases are built by GitHub Actions from version tags, signed, self-checked and published; see the [release notes](docs/en/RELEASING.md) for the process and the [CHANGELOG](CHANGELOG.md) for changes per version.

</details>

## Reporting issues

On [Issues](https://github.com/TeaFishMeow/OttoAI/issues), please state the version, Windows version, reproduction steps, and actual vs. expected behavior.

- Canvas display issues: include your display scaling and theme.
- Terminal sync issues: include the CLI and psmux versions, and whether you were reviewing history at the time.
- Running `ShuoDeDaoLi.exe --selfcheck` checks capture, hotkeys, OCR and recording; results go to `selfcheck.txt` in the data directory.

## License

OttoAI's project code (including v0.7.2) is licensed under the [GNU General Public License v3 (GPL-3.0-only)](LICENSE). You are free to use, modify and redistribute it; when distributing modified versions or binaries you must also provide the corresponding source under GPLv3. Third-party components used by the Windows installer and portable builds, and their licenses, are listed in the [third-party notices](THIRD_PARTY.md).

---

<p align="center">
  <b>说的道理 (ShuoDeDaoLi) is that wheelchair ♿️ You just read; it makes the argument for you.</b>
  <br/><br/>
  If it's useful, give it a ⭐ Star in the top right.
</p>
