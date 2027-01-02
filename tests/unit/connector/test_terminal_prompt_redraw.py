import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _read_until(master_fd, expected, timeout=5):
    output = b""
    deadline = time.time() + timeout
    while expected not in output and time.time() < deadline:
        readable, _, _ = select.select([master_fd], [], [], 0.1)
        if not readable:
            continue
        try:
            chunk = os.read(master_fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        output += chunk
    return output


@pytest.mark.skipif(os.name != "posix", reason="PTY acceptance requires POSIX")
def test_async_output_redraw_preserves_partially_typed_chinese():
    child_code = r"""
import threading
import time

from connector.terminal import terminal_chat


def emit_reminder():
    time.sleep(0.6)
    print("到点了，喝水吧", flush=True)


threading.Thread(target=emit_reminder, daemon=True).start()
session = terminal_chat.PromptSession()
with terminal_chat.patch_stdout():
    text = session.prompt("  测试用户: ")
    print("CAPTURED:" + text, flush=True)
"""
    master_fd, slave_fd = pty.openpty()
    env = os.environ.copy()
    env["TERM"] = "xterm-256color"
    src_path = str(PROJECT_ROOT / "src")
    env["PYTHONPATH"] = f"{src_path}:{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_path
    process = subprocess.Popen(
        [sys.executable, "-c", child_code],
        cwd=PROJECT_ROOT,
        env=env,
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
    )
    os.close(slave_fd)

    try:
        prompt_output = _read_until(master_fd, "测试用户".encode())
        assert "测试用户".encode() in prompt_output

        prefix = "然后每天上"
        suffix = "下午五点半提醒我散步"
        os.write(master_fd, prefix.encode())

        reminder_output = _read_until(master_fd, "到点了，喝水吧".encode())
        assert "到点了，喝水吧".encode() in reminder_output

        os.write(master_fd, (suffix + "\n").encode())
        captured_output = _read_until(master_fd, "CAPTURED:".encode())
        captured_output += _read_until(master_fd, (prefix + suffix).encode())

        process.wait(timeout=5)
        assert ("CAPTURED:" + prefix + suffix).encode() in captured_output
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        os.close(master_fd)
