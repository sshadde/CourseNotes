import sys

from notes_app.credentials import main as credentials
from sync_server.__main__ import main

if __name__ == "__main__":
    if sys.argv[1:2] == ["credentials"]:
        del sys.argv[1]
        credentials()
    else:
        main()
