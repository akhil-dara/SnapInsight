"""A test that opened a window must always be able to leave: a process stuck while it ends cannot be ended by anything else."""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))

# Stands in for Qt's media library, whose clean-up waits for ever when a video had only just been opened.  This one takes
# 30 seconds, so that a failing test leaves nothing behind.
SLOW_CLEAN_UP = """
import ctypes, sys
from tests_support_window import leave
k = ctypes.WinDLL("kernel32")
k.FlsAlloc.argtypes, k.FlsSetValue.argtypes = [ctypes.c_void_p], [ctypes.c_ulong, ctypes.c_void_p]
k.FlsSetValue(k.FlsAlloc(ctypes.cast(k.Sleep, ctypes.c_void_p)), 30000)
print("said before leaving")
leave(4)
"""


class Leaving(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "only Windows runs the libraries' clean-up after ending their threads")
    def test_a_library_that_does_not_finish_its_clean_up_cannot_hold_the_process(self):
        run = subprocess.Popen([sys.executable, "-c", SLOW_CLEAN_UP], stdout=subprocess.PIPE, text=True, env=dict(os.environ, PYTHONPATH=HERE))
        try:
            code = run.wait(10)
        except subprocess.TimeoutExpired:
            self.fail("the process was still there ten seconds after it left")
        finally:
            run.stdout.close()
        self.assertEqual(code, 4)

    def test_what_was_printed_and_the_exit_code_arrive(self):
        run = subprocess.run([sys.executable, "-c", "from tests_support_window import leave\nprint('said before leaving')\nleave(3)"],
                             capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=HERE), timeout=30)
        self.assertEqual((run.returncode, run.stdout.strip()), (3, "said before leaving"))


if __name__ == "__main__":
    unittest.main()
