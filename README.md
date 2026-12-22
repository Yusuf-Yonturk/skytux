# KWinPilot

An open-source alternative to OpenAI Skydive for Claude Code on Linux. KWinPilot lets Claude see and use the windows on your
KDE Plasma 6 Wayland desktop. It is a local [MCP](https://modelcontextprotocol.io) server: Claude asks for a picture of a
window, then clicks, types, scrolls and presses keys in it. You see it happen on your own screen.

![KWinPilot asking whether the assistant may use a browser, with the risks and four answers](docs/permission.png)

KWinPilot itself does not connect to the network or collect data. The pictures do go to the assistant, so its provider
receives them.

This is an early version. It has only been tested on one machine, with Plasma 6.8 and one monitor at 125% scale.

## Permissions

When the assistant wants to use an application for the first time, KWinPilot opens the window shown above. The assistant
cannot see it or click in it. Your answers mean:

| Answer | What it allows |
|---|---|
| Deny | Nothing |
| This time | This one call |
| Always | This application from now on |
| All applications | Every application from now on, including terminals and system settings |

Some windows are always blocked: password managers, password prompts, the lock screen, the Plasma panel, KDE's own
permission dialogs, KWinPilot's permission window and the Claude desktop app.

Windows you have not allowed are painted black in the pictures. If you move the mouse, the current action stops, but the
assistant can start another one. To stop it completely, stop the assistant or end the screen sharing in KDE.

## Install

On Arch, CachyOS and similar:

```sh
sudo pacman -S --needed python-gobject python-pillow gtk3 gst-plugins-base-libs gst-plugin-pipewire
git clone https://github.com/Yusuf-Yonturk/kwinpilot.git ~/kwinpilot
claude mcp add --scope user kwinpilot --env PYTHONPATH="$HOME/kwinpilot" -- /usr/bin/python3 -P -B -m kwinpilot
```

Open the application you want to use, start a new Claude Code session and ask for something like "open Wikipedia in my
browser". KDE asks which monitor to share, along with the mouse and keyboard. Only one monitor can be shared.

KDE's dialog can restore this choice in later sessions. If you let it, KDE will not ask again, and the assistant can use
the applications you allowed without any further question. To pick another monitor or be asked again, delete
`~/.local/state/kwinpilot/portal-token`. To never store it, add `KWINPILOT_REMEMBER=0` after the `PYTHONPATH` value in the
command above.

Allowed applications are in `~/.config/kwinpilot/allowed`, one per line, with `*` for all of them. Delete a line to be
asked again. Sessions that are already running keep their permissions until they end.

You can also allow applications in advance by adding their names, such as `brave-browser`, to the end of the
`claude mcp add` command. The `windows` tool shows the exact names.

To remove it:

```sh
claude mcp remove --scope user kwinpilot
rm -r ~/kwinpilot ~/.config/kwinpilot ~/.local/state/kwinpilot
```

## Risks

- In an allowed application the assistant can do whatever you can. In a browser that includes every site you are logged in
  to. It is told to ask before sending, buying, deleting or publishing, but KWinPilot does not enforce this.
- Text on a web page can trick the assistant into doing something you did not ask for.
- In an allowed terminal it can run any command as you. If the assistant itself runs in that terminal or editor, it can
  also answer its own permission prompts.
- KWinPilot is not a sandbox. If the assistant has other tools, such as a shell, they are not restricted.
- If a window has a transparent background, the picture shows what is behind it.
- Applications are recognized by the name they report, and the built-in lists of terminals and password managers are
  incomplete. Deny anything you do not want the assistant to use.

## Tools

- `windows` lists the open windows and their permissions. It shows titles only for allowed applications.
- `screenshot` returns one window, or the whole monitor with everything you have not allowed painted black.
- `act` runs up to 30 steps (`click`, `drag`, `scroll`, `type`, `key`, `wait`, `wait_stable`) and returns a new picture.
  Before each step it checks that the window is still in front and has not moved.

## How it works

Input and video go through the XDG desktop portal (RemoteDesktop and ScreenCast). Frames are read from PipeWire. Window
positions come from a short KWin script that is loaded over D-Bus. It does not need root or `uinput`, and nothing keeps
running after the session ends.

## Develop

```sh
python -B -m unittest discover -s tests -t .   # no desktop needed
python -B -m tests.live_check                  # uses a window of its own; asks for permission; needs python-cairo
```

## License

MIT. KWinPilot is an independent project and is not affiliated with Anthropic, OpenAI or KDE.
