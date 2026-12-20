import sys
from pathlib import Path

from notes_app.__main__ import main

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--verify-installation":
        from release.installation import verify_installation

        raise SystemExit(verify_installation(Path(sys.argv[2])))
    raise SystemExit(main())
