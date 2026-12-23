"""Python runs this at every start when the folder is on PYTHONPATH.

It lets PollBench run with the stand-in controllers on any system, in the main
process and in the reading process alike.
"""

try:
    import pollbench.system
except ImportError:
    pass  # some other Python, without PollBench
else:
    pollbench.system.WINDOWS = True
