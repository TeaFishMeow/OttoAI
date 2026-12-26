import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["SDD_OCR"] = "none"
os.environ["SDD_NO_CLI_DETECT"] = "1"   # 测试默认不探测真实 CLI；CLI 测试用假的可执行文件显式注入
os.environ["SDD_NO_UPDATE_CHECK"] = "1"  # 测试不联网检查更新；升级测试用本地假服务
# 测试不读使用者真实的 Claude / Codex 会话记录：默认指向空目录，需要记录的测试自己用 monkeypatch 指定
import atexit  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
_REC_HOME = tempfile.mkdtemp(prefix="sdd-test-agent-home-")
atexit.register(shutil.rmtree, _REC_HOME, True)
os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(_REC_HOME, "claude")
os.environ["CODEX_HOME"] = os.path.join(_REC_HOME, "codex")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SDD_HOME", str(tmp_path))
    if sys.platform == "win32":
        # 离屏 App 实例不能抢占桌面上正在使用的全局快捷键或安装鼠标钩子。
        monkeypatch.setattr("sdd.app.App.start_hooks", lambda self: None)
    return tmp_path


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    return app


class FakeAPI:
    """本地假 API：同时模拟 Anthropic /v1/messages 与 OpenAI /chat/completions 的流式输出。只用合成数据。"""

    def __init__(self):
        self.requests = []
        self.gloss_reply = None
        api = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                api.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                is_gloss = "JSON" in json.dumps(body, ensure_ascii=False) and api.gloss_reply is not None
                text = json.dumps(api.gloss_reply, ensure_ascii=False) if is_gloss else "假回答：你好，**世界**。"
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                chunks = [text[i:i + 7] for i in range(0, len(text), 7)]
                if self.path.endswith("/v1/messages"):
                    self.wfile.write(b'event: message_start\ndata: {"type":"message_start"}\n\n')
                    for c in chunks:
                        ev = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": c}}
                        self.wfile.write(f"event: content_block_delta\ndata: {json.dumps(ev)}\n\n".encode())
                    self.wfile.write(b'data: {"type":"message_stop"}\n\n')
                else:
                    for c in chunks:
                        ev = {"choices": [{"delta": {"content": c}}]}
                        self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def fake_api():
    api = FakeAPI()
    yield api
    api.close()
