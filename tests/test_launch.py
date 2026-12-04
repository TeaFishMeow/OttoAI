"""真实入口冒烟：python -m sdd 启动常驻 -> 第二个实例把"显示画布"转交给第一个并立即退出。"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_selfcheck_runs_and_reports(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", SDD_HOME=str(tmp_path), SDD_OCR="none")
    r = subprocess.run([sys.executable, "-m", "sdd", "--selfcheck"], cwd=ROOT, env=env, capture_output=True,
                       timeout=60)
    report = (tmp_path / "selfcheck.txt").read_text(encoding="utf-8")
    assert "RESULT:" in report and "Traceback" not in r.stderr.decode(errors="replace")
    print(report)


def instance_name(home):
    code = "import os,sys; os.environ['SDD_HOME']=sys.argv[1]; from sdd.config import instance_name as f; print(f())"
    env = {k: v for k, v in os.environ.items() if k != "SDD_HOME"}
    return subprocess.run([sys.executable, "-c", code, str(home)], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=30).stdout.strip()


def test_instance_lock_is_per_data_dir(tmp_path, monkeypatch):
    """Windows 回执：使用者正开着旧版时，测试进程（独立 SDD_HOME）连上了使用者的实例、把它的窗口唤起后退出 0。
    锁必须按数据目录区分；默认目录仍沿用旧名，好让新版把"显示画布"转交给正在运行的旧版。"""
    from sdd import APP_NAME
    from sdd.config import instance_name as f
    monkeypatch.delenv("SDD_HOME", raising=False)
    assert f() == APP_NAME
    a, b = instance_name(tmp_path / "a"), instance_name(tmp_path / "b")
    assert a != APP_NAME and b != APP_NAME and a != b
    assert instance_name(tmp_path / "a") == a
    assert instance_name(str(tmp_path / "a") + os.sep + ".") == a          # 同一个目录的不同写法


def test_launch_and_single_instance(tmp_path):
    """在独立数据目录里启动两次：第二次转交给**我们自己的**第一个实例（不碰使用者正在用的那个）。"""
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", SDD_HOME=str(tmp_path), SDD_OCR="none")
    first = subprocess.Popen([sys.executable, "-m", "sdd", "--canvas"], cwd=ROOT, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        time.sleep(2.5)
        assert first.poll() is None, first.stderr.read().decode()
        t0 = time.time()
        second = subprocess.run([sys.executable, "-m", "sdd"], cwd=ROOT, env=env, capture_output=True, timeout=20)
        assert second.returncode == 0
        assert instance_name(tmp_path) in second.stdout.decode(errors="replace")   # 转交给的是这个目录的实例
        assert time.time() - t0 < 15
        assert first.poll() is None  # 第一个仍在常驻
    finally:
        first.terminate()
        out, err = first.communicate(timeout=10)
    assert b"Traceback" not in err, err.decode()
    assert os.path.isdir(tmp_path / "captures")
