# Tiro.exe is Python's own signed pythonw.exe under another name; Tiro._pth beside it puts this folder on the
# path, so this file runs at start-up and opens the Tiro window. app\python\python.exe has its own ._pth without
# this folder, so the worker processes are unaffected.
import os
import sys

# The program folder is never written at run time (it may be read-only, and it is what people share).
# This file's own .pyc is compiled by the build, before this line could take effect.
sys.dont_write_bytecode = True

if os.path.basename(sys.executable).lower() == 'tiro.exe':
    _here = os.path.dirname(os.path.abspath(sys.executable))
    _tcl = os.path.join(_here, 'app', 'python', 'tcl')
    os.environ['TCL_LIBRARY'] = os.path.join(_tcl, 'tcl8.6')
    os.environ['TK_LIBRARY'] = os.path.join(_tcl, 'tk8.6')
    try:
        from tiro_subs import webui   # the HTML window (pywebview); gui.py, the Tk window, is still beside it
        webui.main(list(sys.orig_argv[1:]))
        code = 0
    except BaseException:
        import traceback
        code = 1
        detail = traceback.format_exc()
        try:
            from tiro_subs import paths
            log = paths.log_file()
            os.makedirs(os.path.dirname(log), exist_ok=True)
            with open(log, 'a', encoding='utf-8') as f:
                f.write('Tiro could not start:\n' + detail + '\n')
        except Exception:
            log = '(no log)'
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, 'Tiro could not start.\n\n' + detail[-1500:] + '\nLog: ' + log,
                                         'Tiro', 0x10)
    os._exit(code)
