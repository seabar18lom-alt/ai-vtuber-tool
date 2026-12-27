"""AI 버튜버 제작 툴 v2.3.1 — Windows 무콘솔(--noconsole) uvicorn 로깅 크래시 회귀 테스트.

v2.3.0에서 PyInstaller console=False exe의 sys.stdout/sys.stderr가 None인 상태에서
uvicorn 기본 LOGGING_CONFIG의 DefaultFormatter가 sys.stderr.isatty()를 호출해
`ValueError: Unable to configure formatter 'default'`로 시작이 죽던 문제를 막는다.
"""
from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import os
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _load_launch_gui_module():
    """launch_gui.pyw를 별도 모듈로 로드한다(모듈 레벨 os.chdir은 호출자가 복원)."""
    path = ROOT_DIR / "launch_gui.pyw"
    loader = importlib.machinery.SourceFileLoader("launch_gui_v231_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class TestV231NoConsoleLogging(unittest.TestCase):
    def test_uvicorn_config_ok_with_none_std_streams(self):
        """log_config=None, access_log=False 이면 stdout/stderr가 None이어도 Config가 구성된다."""
        import uvicorn
        from fastapi import FastAPI

        app = FastAPI()
        orig_out, orig_err = sys.stdout, sys.stderr
        try:
            sys.stdout = None
            sys.stderr = None
            config = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=8765,
                log_level="warning",
                log_config=None,
                access_log=False,
            )
            # 기본 LOGGING_CONFIG(DefaultFormatter)를 쓰지 않고 접근 로그도 끈다.
            self.assertIsNone(config.log_config)
            self.assertFalse(config.access_log)
        finally:
            sys.stdout = orig_out
            sys.stderr = orig_err

    def test_launch_gui_source_passes_log_config_none_and_ensures_streams(self):
        src = (ROOT_DIR / "launch_gui.pyw").read_text(encoding="utf-8")
        tree = ast.parse(src)

        # 1) _ensure_std_streams 정의 존재 + stdout/stderr를 devnull로 여는지
        ensure_fn = next(
            (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_ensure_std_streams"),
            None,
        )
        self.assertIsNotNone(ensure_fn, "_ensure_std_streams 정의가 없습니다")
        fn_src = ast.get_source_segment(src, ensure_fn) or ""
        self.assertIn("os.devnull", fn_src)
        self.assertIn("encoding=\"utf-8\"", fn_src)

        # 2) main() 첫 문장에서 _ensure_std_streams() 호출 (setup_file_logging보다 먼저)
        main_fn = next(
            (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "main"),
            None,
        )
        self.assertIsNotNone(main_fn, "main 정의가 없습니다")
        first_stmt = main_fn.body[0]
        self.assertTrue(
            isinstance(first_stmt, ast.Expr)
            and isinstance(first_stmt.value, ast.Call)
            and isinstance(first_stmt.value.func, ast.Name)
            and first_stmt.value.func.id == "_ensure_std_streams",
            "main() 시작 시 _ensure_std_streams()를 호출해야 합니다",
        )

        # 3) uvicorn.Config 호출에 log_config=None, access_log=False 키워드 전달
        uvicorn_calls = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "Config"
            and isinstance(n.func.value, ast.Name)
            and n.func.value.id == "uvicorn"
        ]
        self.assertTrue(uvicorn_calls, "uvicorn.Config 호출이 없습니다")
        call = uvicorn_calls[0]
        kwargs = {kw.arg: kw.value for kw in call.keywords}
        self.assertIn("log_config", kwargs)
        self.assertIsInstance(kwargs["log_config"], ast.Constant)
        self.assertIsNone(kwargs["log_config"].value)
        self.assertIn("access_log", kwargs)
        self.assertIsInstance(kwargs["access_log"], ast.Constant)
        self.assertIs(kwargs["access_log"].value, False)

    def test_ensure_std_streams_redirects_none_to_devnull(self):
        orig_out, orig_err = sys.stdout, sys.stderr
        orig_cwd = os.getcwd()
        created = []
        try:
            mod = _load_launch_gui_module()
            sys.stdout = None
            sys.stderr = None
            mod._ensure_std_streams()
            self.assertIsNotNone(sys.stdout)
            self.assertIsNotNone(sys.stderr)
            self.assertEqual(getattr(sys.stdout, "encoding", "").lower().replace("-", ""), "utf8")
            # devnull로 실제 쓰기가 가능해야 한다
            sys.stdout.write("noconsole regression check\n")
            sys.stdout.flush()
            sys.stderr.write("noconsole regression check\n")
            sys.stderr.flush()
            created = [sys.stdout, sys.stderr]
        finally:
            sys.stdout = orig_out
            sys.stderr = orig_err
            os.chdir(orig_cwd)
            for stream in created:
                try:
                    stream.close()
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
