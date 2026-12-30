import sys

from . import consent, hyprland, news, session
from .mcp import Server
from .policy import Policy, read_gnome_shortcuts, read_shortcuts
from .update import Update


def main():
    apps = sys.argv[1:]
    if any(app.startswith("-") for app in apps):
        print("Usage: skytux [APP...]\nAPP is allowed from the start, '*' allows all; the user is asked about others.",
              file=sys.stderr)
        return 2
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    session.join()  # before anything reads the settings or connects to the desktop
    from .desktop import Desktop

    shortcuts = read_shortcuts() | read_gnome_shortcuts() | hyprland.read_shortcuts()
    policy = Policy(apps, shortcuts)
    Server(Desktop, policy, sys.stdin, sys.stdout, Update(), consent.load, news.take).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
