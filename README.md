# KWinPilot

KWinPilot brings computer use to Linux on KDE Plasma 6 and Wayland. It is a local
[MCP](https://modelcontextprotocol.io) server that lets an AI assistant such as Claude Code see and control the
application windows you allow: it asks for a picture of a window, then clicks, types, scrolls and presses keys in it, on
your screen, while you watch.

![KWinPilot asking whether the assistant may use a browser, with the risks and four answers](docs/permission.png)

It makes no network connections and collects nothing. The pictures go to the assistant you connect it to, and
therefore to that assistant's provider.

> Early version, tested on one machine (Plasma 6.8, one monitor, 125% scale).

## You decide what it may use

The first time the assistant wants an application, KWinPilot opens a window of its own that states the risks and asks
you. The assistant can neither see nor click that window.

| Answer | Meaning |
|---|---|
| Deny | Not now |
| This time | This one call |
| Always | This application, without asking again |
| All applications | Every application, terminals and system settings included, without asking again |

Off limits whatever you answer: password managers and password prompts, the lock screen, the Plasma panel, the desktop's
own permission dialogs, KWinPilot's permission window and the Claude desktop app.

Everything you have not allowed is painted black before a picture leaves the program. Moving the mouse interrupts
what the assistant is doing; to stop it for good, stop it in its own window or end the screen sharing in KDE.

## Install

Arch, CachyOS and similar:

```sh
sudo pacman -S --needed python-gobject python-pillow gtk3 gst-plugins-base-libs gst-plugin-pipewire
git clone https://github.com/Yusuf-Yonturk/kwinpilot.git ~/kwinpilot
claude mcp add --scope user kwinpilot --env PYTHONPATH="$HOME/kwinpilot" -- /usr/bin/python3 -P -B -m kwinpilot
```

Start a new Claude Code session and ask for something: "open Wikipedia in my browser". The application has to be running
already. KDE then asks which monitor to share, together with mouse and keyboard; one monitor can be shared. If you let its
dialog restore that on future sessions, it does not ask again, and nothing stands between the assistant and the
applications you allowed. To be asked in every session, or to choose another monitor, delete
`~/.local/state/kwinpilot/portal-token`; adding `KWINPILOT_REMEMBER=0` after the `PYTHONPATH` value above keeps it from
being stored.

Allowed applications are listed in `~/.config/kwinpilot/allowed`, one per line; `*` stands for all. Delete a line to be
asked again. Names at the end of the `claude mcp add` command, such as `brave-browser`, are allowed without a question;
the `windows` tool shows the exact names. Sessions that are already running keep a permission until they end.

To remove everything:

```sh
claude mcp remove --scope user kwinpilot
rm -r ~/kwinpilot ~/.config/kwinpilot ~/.local/state/kwinpilot
```

## What it does not protect you from

- **An allowed application is allowed entirely.** In your browser the assistant is signed in as you. It is told to
  ask before sending, buying, deleting or publishing, but nothing enforces that.
- **Text on a page can try to steer the assistant.** KWinPilot limits where it can click, not what it believes.
- **An allowed terminal is your whole account.** Whatever the assistant types there runs as you. "All applications"
  includes terminals. If the assistant itself runs in that terminal or editor, it can also answer its own permission
  prompts there.
- **It is not a sandbox.** An assistant that can also run commands can do anything you can.
- A window with a transparent background shows what is behind it, in the picture as on your screen.
- Applications are recognized by the name they give themselves, and the lists of terminals and password managers
  are incomplete. Refuse an application you do not want used.

## Tools

- `windows` lists windows and permissions. Titles appear only for allowed applications.
- `screenshot` returns one window, or the monitor with everything else black.
- `act` runs up to 30 steps (`click`, `drag`, `scroll`, `type`, `key`, `wait`, `wait_stable`) and returns a new
  picture. Each step first checks that the window is still in front and where the picture showed it.

## How it works

Input and video go through the XDG desktop portal (RemoteDesktop and ScreenCast), with frames read from PipeWire.
Window positions come from a short KWin script loaded over D-Bus. There is no `uinput`, no root and no background
service.

## Develop

```sh
python -B -m unittest discover -s tests -t .   # no desktop needed
python -B -m tests.live_check                  # uses a window of its own; asks for permission; needs python-cairo
```

## Credits

The idea comes from desktop agents such as OpenAI's Skydive and from openJiuwen's computer-use project. The code
shares no source with them.

MIT licensed.
