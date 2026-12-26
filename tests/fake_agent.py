"""假的交互式 Claude Code（只用于测试）：在 tmux 窗格里以 raw 模式运行，按真实 CLI 的画法画屏幕。

- 输入框："❯ " + 草稿；空的时候显示淡色占位提示；括号粘贴（ESC[200~ … ESC[201~）里的回车不提交，
  多行粘贴在输入框里显示成 [Pasted text #1 +N lines]（和真的一样）；
- 回车提交：回显 "> 问题"（多行时后续行缩进两格），然后 "✻ Working… (esc to interrupt)" 一会儿，
  先做一次"工具调用"（⏺ Bash(…) + ⎿ 输出），再给最终回答 "⏺ ECHO <第一行> | 附图 N"；
- 问题里含 APPROVE：先弹出 "Do you want to proceed?" 审批框，**只有在终端里按 1/2 才继续**；
- Ctrl+J 在输入框里换行（和真的 Claude Code / Codex 一样），输入框按行显示、光标移到下一行；
  FAKE_AGENT_NO_CJ=1 时忽略 Ctrl+J（模拟不支持换行键的终端）；
- Ctrl+U 清空输入框；每次提交把收到的完整文字追加写到 $FAKE_AGENT_LOG（JSON 一行）。

0.5.3：像真的 Claude Code 一样写自己的会话记录（启动参数里有 --session-id / --resume 时）：
- $CLAUDE_CONFIG_DIR/projects/<cwd 换成 ->/<id>.jsonl：提问一条 user；工具调用一条 assistant(stop_reason=tool_use)；
  最终回答一条 assistant(stop_reason=end_turn)；
- $CLAUDE_CONFIG_DIR/sessions/<pid>.json：当前会话 id + 进程启动时间（/clear 之后换成新的 id、新的记录文件）；
- 问题里含 LONG：最终回答很长（几千字、含顶格行），屏幕上只画开头一段——读屏读不全，记录里是完整的；
- FAKE_AGENT_DROP_ENTER=N：前 N 次回车被吞掉（模拟回车落进了复制模式），问题留在输入框里；
- Ctrl+L：整屏重画、旧内容全没了（模拟窗口大小变化后的重画），记录不受影响。

0.5.4：
- 记录的每一行带 timestamp（和真的一样，ISO 8601 UTC）；
- FAKE_AGENT_GRAY_SPACES=1：输入框里的空格画成灰色（真实 Claude 在 Windows 上实测 SGR 0;38;5;246）；
- FAKE_AGENT_HIDE_DRAFT=1：输入框里有字也照样画占位提示（模拟"粘贴进去了但屏幕上认不出来"）。

0.6.6：FAKE_AGENT_ASYNC=1：回答期间照样收键盘（和真的一样）。忙的时候按回车 = 排进 Agent 自己的队列
（记录里写 queue-operation enqueue）；下一个工具调用结束时并进这一轮（remove + attachment queued_command，
屏幕上回显 "> 问题"）；这一轮里没有工具边界了就等答完再当成新的一轮（dequeue + user）。审批框的 1/2 也照样收。
"""
import codecs
import json
import os
import re
import queue
import shutil
import sys
import threading
import time
import uuid

# termios / tty 只在交互模式（main，跑在 tmux 窗格里）用：Windows 上没有这两个模块，
# 而 -p / stream-json 两种一次性模式在 Windows 上也要能跑（顺便问、完整分叉的测试）。

RULE = "─" * 60
NO_CJ = os.environ.get("FAKE_AGENT_NO_CJ") == "1"
DELAY = float(os.environ.get("FAKE_AGENT_DELAY", "0.6"))
LOG = os.environ.get("FAKE_AGENT_LOG", "")
DROP_ENTER = int(os.environ.get("FAKE_AGENT_DROP_ENTER", "0") or 0)
CFG = os.environ.get("CLAUDE_CONFIG_DIR", "")
GRAY_SPACES = os.environ.get("FAKE_AGENT_GRAY_SPACES") == "1"
HIDE_DRAFT = os.environ.get("FAKE_AGENT_HIDE_DRAFT") == "1"
ASYNC = os.environ.get("FAKE_AGENT_ASYNC") == "1"
GRAY_PROMPT = os.environ.get("FAKE_AGENT_GRAY_PROMPT", "1" if ASYNC else "0") == "1"   # 忙时提示符是灰的（异步模式默认开）
LOCK = threading.RLock()        # 异步模式：画屏幕 / 写记录 / 改输入框都在锁里
QUEUED = []                     # 忙的时候回车排进来的（还没并进这一轮的）
ANSWERS = queue.Queue()         # 异步模式：审批框的按键


def _arg(name):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv and sys.argv.index(name) + 1 < len(sys.argv) else ""


SESSION = _arg("--session-id") or _arg("--resume")


def long_answer(first):
    paras = [f"第 {i} 段：关于「{first}」的完整说明。" + "细节" * 40 for i in range(1, 31)]
    return f"ECHO {first} | 长回答开始\n\n" + "\n\n".join(paras) + "\n\n结论：这是最后一段。"


def _record_path():
    return os.path.join(CFG, "projects", re.sub(r"[^A-Za-z0-9]", "-", os.getcwd()), f"{SESSION}.jsonl")


def record(entry):
    if not (CFG and SESSION):
        return
    with LOCK:
        _record(entry)


def _record(entry):
    os.makedirs(os.path.dirname(_record_path()), exist_ok=True)
    entry.setdefault("cwd", os.getcwd())
    entry.setdefault("sessionId", SESSION)
    seconds, millis = divmod(time.time_ns() // 1_000_000, 1000)
    entry.setdefault("timestamp", time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + f".{millis:03d}Z")
    with open(_record_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def write_pid_file():
    if not (CFG and SESSION):
        return
    with open("/proc/self/stat", "rb") as f:
        st = f.read().decode()
    start = st[st.rfind(")") + 2:].split()[19]
    os.makedirs(os.path.join(CFG, "sessions"), exist_ok=True)
    with open(os.path.join(CFG, "sessions", f"{os.getpid()}.json"), "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "sessionId": SESSION, "cwd": os.getcwd(), "procStart": start,
                   "kind": "interactive", "status": "idle"}, f)

transcript = [" ✻ Claude Code (synthetic test double)", "   cwd: " + os.getcwd(), ""]
buf = ""
pasted = False          # 真实 Claude 把单次含至少三个换行的粘贴折叠成 [Pasted text]
status = ""
dialog = None


def draw():
    with LOCK:
        _draw()


def _draw():
    cols, rows = shutil.get_terminal_size((160, 48))
    tail = list(transcript)
    if status:
        tail.append(status)
    if dialog:
        tail += dialog
    if "\n" in buf and pasted:
        rows_in = [f"[Pasted text #1 +{buf.count(chr(10))} lines]"]
    else:
        rows_in = buf.split("\n")
    if GRAY_SPACES:
        rows_in = [r.replace(" ", "\x1b[0;38;5;246m \x1b[0m") for r in rows_in]
    if buf and not HIDE_DRAFT:
        # 和真的 Claude 一样：忙的时候提示符画成灰色（Windows 回执 "\x1b[0;38;5;246m❯ \x1b[0m字…"）
        mark = "\x1b[0;38;5;246m❯ \x1b[0m" if (status and GRAY_PROMPT) else "❯ "
        composer = [mark + rows_in[0] + ("\x1b[0m" if status and GRAY_PROMPT else "")] + ["  " + r for r in rows_in[1:]]
    else:
        composer = ['❯ \x1b[2mTry "edit <filepath> to..."\x1b[0m']
    body = tail[-(rows - 3 - len(composer)):]
    out = body + [RULE] + composer + [RULE, "  ? for shortcuts"]
    sys.stdout.write("\x1b[H\x1b[2J" + "\r\n".join(out))
    row = len(body) + 1 + len(composer)               # 光标所在的输入框行（1 起）
    col = 3 + (len(rows_in[-1].replace("\x1b[0;38;5;246m \x1b[0m", " ")) if buf and not HIDE_DRAFT else 0)
    sys.stdout.write(f"\x1b[{row};{col}H")
    sys.stdout.flush()


def log(entry):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def wait_key(allowed):
    if ASYNC:
        while True:
            ch = ANSWERS.get()
            if ch in allowed:
                return ch
    dec = codecs.getincrementaldecoder("utf-8")()
    while True:
        s = dec.decode(os.read(0, 64))
        for ch in s:
            if ch in allowed:
                return ch


def submit(q):
    global status, dialog, SESSION
    lines = q.split("\n")
    if q.strip() == "/clear":                       # 和真的一样：开一段新的对话，换会话 id 和记录文件
        SESSION = str(uuid.uuid4()) if SESSION else ""
        write_pid_file()
        transcript[3:] = []
        draw()
        return
    record({"type": "user", "message": {"role": "user", "content": q}})
    transcript.append("> " + lines[0])
    transcript.extend("  " + ln for ln in lines[1:])
    transcript.append("")
    status = "✻ Working… (esc to interrupt)"
    draw()
    time.sleep(DELAY)
    if "APPROVE" in q:
        status = ""
        dialog = ["⏺ Bash(touch approved.txt)", "", " Do you want to proceed?", " ❯ 1. Yes", "   2. No"]
        draw()
        k = wait_key("12")
        dialog = None
        log({"approval": k})
        status = "✻ Working… (esc to interrupt)"
        draw()
        time.sleep(DELAY / 2)
    n_img = sum(1 for ln in lines if ln.startswith("[附图"))
    if "STEPS" in q:                                # 0.6.6：几步工具调用，中间停一下（测"最新进展"）
        for k in range(int(os.environ.get("FAKE_AGENT_STEPS", "3"))):
            record({"type": "assistant", "message": {"id": f"s{k}", "role": "assistant", "stop_reason": "tool_use",
                                                     "content": [{"type": "tool_use", "id": f"tu{k}", "name": "Read",
                                                                  "input": {"file_path": f"/w/step{k}.py"}}]}})
            record({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"tu{k}", "content": "x"}]}})
            fold_queued()
            time.sleep(DELAY)
    record({"type": "assistant", "message": {"role": "assistant", "stop_reason": "tool_use", "content": [
        {"type": "text", "text": "先跑一下命令（中间解说，不是回答）"}, {"type": "tool_use", "name": "Bash", "input": {}}]}})
    record({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]}})
    if "LONG" in q:
        full = long_answer(lines[0].strip())
        # 屏幕上：开头一段，后面是顶格行（读屏会在这里断开）——和长回答在真终端里读不全一样
        shown = full.split("\n\n")
        transcript.extend(["⏺ Bash(echo tool)", "  ⎿  tool-output-not-the-answer", "", "⏺ " + shown[0],
                           "顶格的一行：读屏到这里就断了"] + ["  " + p for p in shown[1:]] + [""])
    else:
        full = f"ECHO {lines[0].strip()} | 附图 {n_img}"
        transcript.extend(["⏺ Bash(echo tool)", "  ⎿  tool-output-not-the-answer", "", "⏺ " + full, ""])
    # 和真的一样：同一条消息分两行写，只有 thinking 的那一行就已经带着 end_turn，正文在后一行
    mid = "msg_" + uuid.uuid4().hex[:12]
    record({"type": "assistant", "message": {"id": mid, "role": "assistant", "stop_reason": "end_turn",
                                             "content": [{"type": "thinking", "thinking": "（思考）"}]}})
    if os.environ.get("FAKE_AGENT_EARLY_IDLE") == "1":     # 屏幕已经空闲，正文那一行还没写进记录
        status = ""
        draw()
    time.sleep(float(os.environ.get("FAKE_AGENT_THINK_GAP", "0.4")))
    record({"type": "assistant", "message": {"id": mid, "role": "assistant", "stop_reason": "end_turn",
                                             "content": [{"type": "text", "text": full}]}})
    status = ""
    log({"prompt": q})
    draw()


def fold_queued():
    """工具调用结束：排着的消息并进这一轮（和真的 Claude 一样）。"""
    with LOCK:
        got, QUEUED[:] = list(QUEUED), []
        for q in got:
            record({"type": "queue-operation", "operation": "remove", "content": q})
            record({"type": "attachment", "attachment": {"type": "queued_command", "prompt": q,
                                                         "commandMode": "prompt", "origin": {"kind": "human"}}})
            transcript.append("> " + q.split("\n")[0])
            log({"steer": q})
    if got:
        draw()


def worker(q):
    """异步模式的一轮：答完以后，还排着的消息一条条当成新的一轮。"""
    while q is not None:
        submit(q)
        with LOCK:
            q = QUEUED.pop(0) if QUEUED else None
            if q is not None:
                record({"type": "queue-operation", "operation": "dequeue", "content": q})


RUNNING = None


def restore():
    """--resume <id>：和真的 Claude 一样，先把那段对话的旧轮次重画出来。
    旧轮次来自工作目录里的 .fake_resume_<id>.json（[[问题, 回答], …]，测试写入）；没有这个文件就是空白欢迎页。"""
    if "--resume" not in sys.argv:
        return
    sid = sys.argv[sys.argv.index("--resume") + 1] if sys.argv.index("--resume") + 1 < len(sys.argv) else ""
    path = os.path.join(os.getcwd(), f".fake_resume_{sid}.json")
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as f:
        for q, a in json.load(f):
            transcript.extend(["> " + q, "", f"⏺ {a}", ""])


def btw_mode():
    """-p --input-format stream-json（0.6.1「顺便问」）：和真的一样从标准输入收控制请求，
    initialize 回 success；side_question 回 {"response": 回答}。标准输入关掉就退出。
    FAKE_AGENT_BTW=null：回答为 null（新进程里建不出上下文时真的 Claude 会这样）；=error：回错误；=exit：直接退出。"""
    how = os.environ.get("FAKE_AGENT_BTW", "ok")
    sid = _arg("--resume")
    for ln in sys.stdin:
        try:
            req = json.loads(ln)
        except ValueError:
            continue
        if req.get("type") != "control_request":
            continue
        r, rid = req.get("request") or {}, req.get("request_id")
        if r.get("subtype") == "initialize":
            body = {"subtype": "success", "request_id": rid, "response": {"commands": []}}
        elif r.get("subtype") == "side_question":
            q = r.get("question", "")
            log({"btw": q, "argv": sys.argv[1:]})
            if how == "exit":
                return
            if how == "error":
                body = {"subtype": "error", "request_id": rid, "error": "side_question_busy"}
            else:
                body = {"subtype": "success", "request_id": rid, "response": {
                    "response": None if how == "null" else f"BTW {q} | 来自 {sid}", "synthetic": False}}
        else:
            continue
        sys.stdout.write(json.dumps({"type": "system", "subtype": "noise"}) + "\n")   # 其他消息要能跳过
        sys.stdout.write(json.dumps({"type": "control_response", "response": body}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def print_mode():
    """-p（一次性分叉）：问题从标准输入来，打印一个 JSON 结果就退出；不碰交互会话的记录。"""
    if _arg("--input-format") == "stream-json":
        btw_mode()
        return
    q = sys.stdin.read().strip()
    log({"fork": q, "argv": sys.argv[1:]})
    sid = _arg("--resume")
    print(json.dumps({"type": "result", "is_error": False, "session_id": str(uuid.uuid4()),
                      "result": f"FORK {q} | 来自 {sid} | fork={'--fork-session' in sys.argv}"}, ensure_ascii=False))


def _utf8_stdio():
    """和真的 CLI 一样，标准输入输出一律 UTF-8（Windows 上管道默认是本地代码页，中文会乱）。"""
    for s in (sys.stdin, sys.stdout):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def main():
    global buf, pasted, DROP_ENTER, RUNNING
    if "-p" in sys.argv:
        _utf8_stdio()
        print_mode()
        return
    import termios
    import tty
    restore()
    write_pid_file()
    fd = 0
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    sys.stdout.write("\x1b[?2004h")
    dec = codecs.getincrementaldecoder("utf-8")()
    pasting = False
    pending = ""
    paste_start = 0
    try:
        draw()
        while True:
            data = os.read(fd, 4096)
            if not data:
                break
            pending += dec.decode(data)
            while pending:
                if pending.startswith("\x1b[200~"):
                    pasting, pending = True, pending[6:]
                    paste_start = len(buf)
                    continue
                if pending.startswith("\x1b[201~"):
                    pasting, pending = False, pending[6:]
                    pasted |= buf.count("\n", paste_start) >= 3
                    draw()
                    continue
                if pending.startswith("\x1b") and len(pending) < 6 and \
                        ("\x1b[200~".startswith(pending) or "\x1b[201~".startswith(pending)):
                    break                              # 不完整的括号粘贴标记：等下一块
                ch, pending = pending[0], pending[1:]
                if ASYNC and RUNNING is not None and RUNNING.is_alive() and dialog and ch in "12" and not pasting:
                    ANSWERS.put(ch)                   # 审批框：只收 1 / 2
                    continue
                if pasting:
                    buf += "\n" if ch in "\r\n" else ch
                elif ch == "\n":                      # Ctrl+J：换行，不提交
                    if not NO_CJ:
                        buf += "\n"
                        draw()
                elif ch == "\x0c":                    # Ctrl+L：整屏重画，旧内容都没了
                    transcript[3:] = []
                    sys.stdout.write("\x1b[3J")
                    draw()
                elif ch == "\r" and DROP_ENTER > 0 and buf.strip():
                    DROP_ENTER -= 1                   # 这次回车没进到 Agent（落进了复制模式）
                elif ch == "\r" and ASYNC:
                    if buf.strip():
                        with LOCK:
                            q, buf, pasted = buf, "", False
                            if RUNNING is not None and RUNNING.is_alive():
                                record({"type": "queue-operation", "operation": "enqueue", "content": q})
                                QUEUED.append(q)
                                log({"enqueue": q})
                                draw()
                            else:
                                RUNNING = threading.Thread(target=worker, args=(q,), daemon=True)
                                RUNNING.start()
                    else:
                        draw()
                elif ch == "\r":
                    if buf.strip():
                        q, buf, pasted = buf, "", False
                        submit(q)
                    else:
                        draw()
                elif ch == "\x15":
                    buf, pasted = "", False
                    draw()
                elif ch == "\x7f":
                    buf = buf[:-1]
                    draw()
                elif ch == "\x03":
                    return
                elif ch >= " ":
                    buf += ch
                    draw()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def make_exe(dirpath: str, name: str, src: str) -> str:
    """在 dirpath 下生成一个能直接启动的测试替身，返回它的路径。
    POSIX：带 #! 的脚本（进程名就是 name，产品按进程树核对 Agent）。
    Windows：不能直接执行脚本（WinError 193），生成 name.py + name.cmd（和 npm 装的 claude.cmd 一样是 .cmd）。"""
    os.makedirs(dirpath, exist_ok=True)
    if os.name == "nt":
        script = os.path.join(dirpath, name + ".py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(src)
        path = os.path.join(dirpath, name + ".cmd")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f'@"{sys.executable}" -X utf8 "{script}" %*\n')      # 文本模式：Windows 上自动写成 \r\n
        return path
    path = os.path.join(dirpath, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"#!{sys.executable}\n" + src)
    os.chmod(path, 0o755)
    return path


def install(dirpath: str, name: str = "claude") -> str:
    """在 dirpath 下生成一个名叫 claude 的可执行文件（见 make_exe）。"""
    with open(os.path.abspath(__file__), encoding="utf-8") as f:
        src = f.read()
    return make_exe(dirpath, name, src)


if __name__ == "__main__":
    main()
