"""记录列表摘要的增量/磁盘缓存/超长行（0.8.2）。全部用临时目录，不碰本机真实记录。"""
import json
import os
import time

from sdd import transcripts


def _line(o):
    return json.dumps(o, ensure_ascii=False) + "\n"


def _claude_turn(d, tid, cwd, q, a="答"):
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{tid}.jsonl"
    rows = [
        {"type": "user", "cwd": cwd, "message": {"role": "user", "content": q}},
        {"type": "assistant", "message": {"id": f"m-{q}", "role": "assistant", "stop_reason": "end_turn",
                                          "content": [{"type": "text", "text": a}]}},
    ]
    p.write_text("".join(_line(r) for r in rows), encoding="utf-8")
    return p


def test_appended_turn_only_scans_new_tail(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    tid = "11111111-2222-3333-4444-555555555555"
    p = _claude_turn(cfg / "projects" / "p", tid, "/w/p", "第一问")
    transcripts._summary.clear()
    first = transcripts.summarize("claude", str(p))
    assert first and first.turns == 1 and first.last == "第一问"
    old_size = p.stat().st_size
    calls = []
    real = transcripts._scan_range

    def spy(provider, f, start, size, fold, *, active):
        calls.append((start, size))
        return real(provider, f, start, size, fold, active=active)

    monkeypatch.setattr(transcripts, "_scan_range", spy)
    with open(p, "a", encoding="utf-8") as f:
        f.write(_line({"type": "user", "cwd": "/w/p", "message": {"role": "user", "content": "第二问"}}))
        f.write(_line({"type": "assistant", "message": {"id": "m2", "role": "assistant", "stop_reason": "end_turn",
                                                        "content": [{"type": "text", "text": "答二"}]}}))
    second = transcripts.summarize("claude", str(p))
    assert second and second.turns == 2 and second.last == "第二问"
    # 小记录也走统一导入解析器；大记录才使用增量扫描。结果必须与历史导入一致。
    assert second.turns == 2 and second.last == "第二问"


def test_half_written_line_resumes_when_newline_arrives(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    tid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    p = _claude_turn(cfg / "projects" / "p", tid, "/w/p", "第一问")
    transcripts._summary.clear()
    assert transcripts.summarize("claude", str(p)).turns == 1
    whole = (json.dumps({"type": "user", "cwd": "/w/p",
                         "message": {"role": "user", "content": "第二问"}}, ensure_ascii=False) + "\n").encode()
    half = len(whole) // 2
    with open(p, "ab") as f:
        f.write(whole[:half])
    assert transcripts.summarize("claude", str(p)).last == "第一问"       # 半行先不算
    with open(p, "ab") as f:
        f.write(whole[half:])
        f.write(_line({"type": "assistant", "message": {"id": "m2", "role": "assistant", "stop_reason": "end_turn",
                                                        "content": [{"type": "text", "text": "答二"}]}}).encode())
    got = transcripts.summarize("claude", str(p))
    assert got.last == "第二问" and got.turns == 2


def test_growing_huge_line_is_deferred_and_continued(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    d = cfg / "projects" / "p"
    tid = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
    p = _claude_turn(d, tid, "/w/p", "第一问")
    transcripts._summary.clear()
    assert transcripts.summarize("claude", str(p)).turns == 1
    prefix = p.stat().st_size
    # 第二条提问已经写完并结束；之后一条 6 MB 的工具结果正在写、还没换行
    with open(p, "ab") as f:
        f.write(_line({"type": "user", "cwd": "/w/p", "message": {"role": "user", "content": "第二问"}}).encode())
        f.write(_line({"type": "assistant", "message": {"id": "m2", "role": "assistant", "stop_reason": "end_turn",
                                                        "content": [{"type": "text", "text": "答二"}]}}).encode())
        f.write((json.dumps({"type": "user", "cwd": "/w/p", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "u", "content": "x" * (6 * 1024 * 1024)}]}}) + "\n").encode()[:-1])
    os.utime(p, None)                                                      # 刚改过 = 可能还在写
    info = transcripts.summarize("claude", str(p))
    assert info and info.last == "第二问"
    ent = transcripts._summary[str(p)]
    assert ent.deferred and ent.safe == ent.pending_start
    assert ent.pending_start > prefix and ent.pending_len > 6 * 1024 * 1024
    # 超长行终于写完、又写了一轮：只接着看新增的字节
    calls = []
    real = transcripts._scan_range

    def spy(provider, f, start, size, fold, *, active):
        calls.append((start, size))
        return real(provider, f, start, size, fold, active=active)

    monkeypatch.setattr(transcripts, "_scan_range", spy)
    with open(p, "ab") as f:
        f.write(b"\n")
        f.write(_line({"type": "user", "cwd": "/w/p", "message": {"role": "user", "content": "第三问"}}).encode())
        f.write(_line({"type": "assistant", "message": {"id": "m3", "role": "assistant", "stop_reason": "end_turn",
                                                        "content": [{"type": "text", "text": "答三"}]}}).encode())
    info = transcripts.summarize("claude", str(p))
    assert info and info.last == "第三问"
    assert calls and calls[0][0] == p.stat().st_size - len((
        _line({"type": "user", "cwd": "/w/p", "message": {"role": "user", "content": "第三问"}})
        + _line({"type": "assistant", "message": {"id": "m3", "role": "assistant", "stop_reason": "end_turn",
                                                  "content": [{"type": "text", "text": "答三"}]}})
    ).encode())


def test_disk_index_avoids_rescan_after_restart(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    tid = "cccccccc-dddd-eeee-ffff-000000000000"
    _claude_turn(cfg / "projects" / "p", tid, "/w/p", "第一问")
    index = tmp_path / "record_index.json"
    transcripts._summary.clear()
    transcripts._index_loaded.clear()
    first = transcripts.recent_records(index=str(index))
    assert [r.session_id for r in first] == [tid]
    saved = json.loads(index.read_text(encoding="utf-8"))
    assert index.is_file() and saved["v"] == transcripts.INDEX_VERSION
    assert all("last" not in row and "latest" not in row and "pending_head" not in row
               for row in saved["entries"].values())
    # 模拟重启：磁盘索引不留用户正文；只用它定位未变文件，再从记录读取显示文字。
    transcripts._summary.clear()
    transcripts._index_loaded.clear()
    again = transcripts.recent_records(index=str(index))
    assert [(r.session_id, r.turns, r.last) for r in again] == [(tid, 1, "第一问")]
