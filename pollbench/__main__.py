"""Entry point for `python -m pollbench`.

This also works where Windows refuses to start the generated pollbench.exe,
because it runs through the Python you already have.
"""

import sys

if sys.version_info < (3, 12):
    sys.exit(
        "PollBench needs Python 3.12 or newer. This is Python %d.%d."
        % sys.version_info[:2]
    )

from .cli import main  # noqa: E402  (the version check has to come first)

if __name__ == "__main__":
    sys.exit(main())
