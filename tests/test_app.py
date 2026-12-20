from pathlib import Path

from localdive.app import is_leftover

ROOT = Path(r"C:\Proj\LocalDive")


def test_service_with_project_cwd_is_leftover():
    assert is_leftover(["python.exe", "-m", "localdive.service"], r"C:\Py\python.exe", str(ROOT), ROOT)


def test_ui_with_project_path_is_leftover():
    cmd = [r"C:\Proj\LocalDive\.venv\Scripts\pythonw.exe", "-m", "localdive.ui"]
    assert is_leftover(cmd, cmd[0], r"C:\Windows", ROOT)


def test_our_llama_server_is_leftover():
    exe = r"C:\Proj\LocalDive\tools\llama.cpp\llama-server.exe"
    assert is_leftover([exe, "-m", "x.gguf"], exe, "", ROOT)


def test_other_llama_server_and_other_python_are_not():
    assert not is_leftover(["llama-server.exe"], r"D:\other\llama-server.exe", "", ROOT)
    assert not is_leftover(["python.exe", "-m", "http.server"], r"C:\Py\python.exe", str(ROOT), ROOT)
    assert not is_leftover(["python.exe", "-m", "localdive.service"], r"C:\Py\python.exe", r"D:\elsewhere", ROOT)
