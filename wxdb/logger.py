"""Minimal logger stub so the vendored WeChat DB module can run standalone."""
import sys


class _Log:
    def _emit(self, level, msg, *args):
        try:
            text = msg % args if args else msg
        except Exception:
            text = f"{msg} {args}"
        stream = sys.stderr if level in ("WARNING", "ERROR") else sys.stdout
        try:
            print(f"[{level}] {text}", file=stream, flush=True)
        except Exception:
            pass

    def debug(self, msg, *a):
        if _VERBOSE:
            self._emit("DEBUG", msg, *a)

    def info(self, msg, *a):
        self._emit("INFO", msg, *a)

    def warning(self, msg, *a):
        self._emit("WARNING", msg, *a)

    def error(self, msg, *a):
        self._emit("ERROR", msg, *a)

    def success(self, msg, *a):
        self._emit("OK", msg, *a)


_VERBOSE = False
wxlog = _Log()
