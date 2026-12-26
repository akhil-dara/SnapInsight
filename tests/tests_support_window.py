"""Ending the process of a test that opened a window."""
import os
import sys


def leave(code: int = 0):
    """End this process now, without letting the libraries clean up.

    os._exit lets them: Windows first ends the process's other threads, then runs every library's clean-up.  Qt's media
    library waits there for a worker of its own, which is gone by then, so if a video had only just been opened the wait
    never ends.  A process stuck like that cannot be ended from Task Manager either.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    if os.name == "nt":
        import ctypes
        ctypes.WinDLL("kernel32").TerminateProcess(ctypes.c_void_p(-1), code)     # -1 stands for this process
    os._exit(code)
