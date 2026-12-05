"""Run the shared Office soffice command from this skill."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "_office_common"))
from office.soffice import run_soffice

if __name__ == "__main__":
    sys.exit(run_soffice(sys.argv[1:]).returncode)
