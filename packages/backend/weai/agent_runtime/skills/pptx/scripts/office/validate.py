"""Run the shared Office validate command from this skill."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "_office_common"))
from office.validate import main

if __name__ == "__main__":
    main()
