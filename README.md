<p align="center"><img src="docs/banner.png" width="100%" alt="SkyTux: Claude, using the windows on your Linux desktop"></p>

<p align="center">
<b>You ask, Claude does it on your screen.</b><br>
An open-source alternative to OpenAI Skydive for Claude Code on Linux.
</p>

<p align="center">
<a href="https://yusufyonturk.com/skytux/">Website</a> ·
<a href="#what-you-see-while-it-works">What you see</a> ·
<a href="#install">Install</a> ·
<a href="#permissions">Permissions</a> ·
<a href="#risks">Risks</a> ·
<a href="#tools">Tools</a> ·
<a href="#how-it-works">How it works</a>
</p>

<p align="center">
<a href="https://www.tensorblock.co/mcp/servers/github-yusuf-yonturk-skytux-79469ac3"><img src="https://mcp-index.tensorblock.co/v1/servers/github-yusuf-yonturk-skytux-79469ac3/badge.svg" alt="Indexed on TensorBlock MCP Index"></a>
<a href="https://www.opensourcealternatives.to/item/skytux"><img src="https://www.opensourcealternatives.to/badge-osa.svg" alt="As seen on Open Source Alternatives"></a>
</p>

<p align="center"><img src="docs/demo.gif" width="800" alt="Claude drawing a sunset over mountains in Affinity with the mouse and keyboard, sped up"></p>

<p align="center"><i>Claude draws a landscape in Affinity through SkyTux. All recordings here are sped up.</i></p>

| Sorting 200 files into folders | Reading a web page and filling in a report |
|---|---|
| ![Claude filtering mixed files in Dolphin and moving them into seven folders](docs/demo-files.gif) | ![Claude scrolling through the SkyTux page in a browser, then typing a report in ONLYOFFICE](docs/demo-report.gif) |

## What it does

- **Sees a window** when it asks for a picture of it, and only if you allowed that application.
- **Clicks, types, scrolls and presses keys** in it, and starts applications.
- **Works in front of you.** You see everything happen on your own screen. Move the mouse and it stops until you say "go on".
- **Asks first.** It needs your permission before it looks at or uses an application. Known password managers and the
  lock screen are always blocked.
- **Collects nothing.** The pictures do go to the assistant, so its provider receives them. SkyTux itself uses the network
  for one thing: when a session starts, it asks GitHub for the latest version and, only if you agree, installs it. See
  [Update](#update).

It is a local [MCP](https://modelcontextprotocol.io) server, so it also works with Codex and ChatGPT.

## What you see while it works

<p align="center"><img src="docs/status.gif" width="720" alt="A pill with a penguin that says 'Firefox, filling in the search box', an orange light around the mouse, and a wave where it is about to click"></p>

- **An orange light** surrounds the mouse while the assistant uses it.
- **A pill at the top of the screen** says which application it is in and what it is doing there. It also shows when the
  assistant only looks at a window, and when it waits for your permission.
- **A small wave** spreads from the place it is about to press.

The assistant describes its work in a few words of your language. If that would repeat text it types, SkyTux shows only
the kind of step instead, such as "Typing".

None of this takes your clicks, and the assistant does not get it in its pictures. KDE Plasma and
GNOME have all three, Hyprland only the light so far. On KDE Plasma, screenshots and screen recordings leave all of it
out, so the picture above is drawn from the same code and not recorded. On GNOME, screenshots leave it out.

## Write to it from the top of the screen

Only on KDE Plasma and GNOME. Tell the assistant to listen, and a box opens at the top of the screen. What you write there and send
with Return arrives in the chat you have open, so you do not have to go back to its window. The box closes while the
assistant works, and comes back with its answer.

The first box takes the keyboard. Later ones do not, because you may be writing somewhere else: click in the box first.
Press Esc in it, or its cross, to end this. The assistant cannot see the box or type into it.

Claude Code moves a wait of more than two minutes to the background, so you can go on using the chat meanwhile.

## Let it work in the background

Only on KDE Plasma. Tell the assistant to do something in the background, and it works on a second desktop that is on no
monitor and has a mouse and keyboard of its own. You go on with your own work. A small blue bar at the top of your screen
says what it is doing there, and its Stop button ends the work at once. Its Watch button opens a window that shows that desktop
live, in a thin pane of glass, with a light on the assistant's mouse and a wave where it presses. At first you only watch:
nothing you press reaches the work. Drag the picture to move the window, and double-click it to enlarge it. It closes when the
work is done.

To take part, turn on the switch at the top of that window. Your mouse and keyboard then work on the hidden desktop, and the
assistant waits until you turn it off or close the window. After that it has to look at the screen again before it goes on. While
the switch is on, move the window by its penguin.

When the work is done, the bar says so and asks whether to open the files that came out of it. The question stays until you
answer it. The first time, you can untick "Ask every time" there. Files then open without a question, and the bar only tells
you. If your screen was locked, it waits until you are back. You can change your choice in the settings, which the gear opens.

- It is for files and documents. Browsers, web applications, Flatpaks and Snaps do not work there yet. Neither does an
  application that you have running yourself, unless it belongs to KDE or GNOME, because it could open on your screen.
- It needs `bubblewrap`, which many systems have already: `sudo pacman -S --needed bubblewrap`.
- Applications that need X11 do not work there, for example those that run in Wine.
- The hidden desktop takes about 200 MB of memory, and as much more as the applications on it need. All of that is free
  again when the work ends.
- Moving your mouse does not stop it. It still needs your permission for each
  application, and asks on your screen.
- Your files are the same in both places. Do not work on the same file at the same time.
- Stop closes everything on that desktop. What was not saved is lost.
- Locking your screen does not stop it.

## Which desktops

This is an early version.

| Desktop | Tested | Not supported |
|---|---|---|
| **KDE Plasma** | 6.8, on one machine with one monitor at 125% scale | |
| **GNOME** | Only in containers with one monitor: 51 at 100%, 125% and 200%; 46 (Ubuntu 24.04) and 50 (Ubuntu 26.04) at 100%. The pill, the wave and the box only on 51 at 100% | Other versions |
| **Hyprland** | 0.57.2, only in a window on another desktop, not in a session of its own | Before 0.57 |

## Permissions

When the assistant wants to use an application for the first time, SkyTux opens this window. The assistant cannot see it
or click in it.

![SkyTux asking whether the assistant may use a browser, with the risks and four answers](docs/permission.png)

Your answers mean:

| Answer | What it allows |
|---|---|
| Deny | Nothing |
| This time | This one call |
| Always | This application from now on |
| All applications | Every application from now on, including terminals and system settings |

You can take back "Always" and "All applications" in the settings.

Starting an installed application needs no permission. Looking at it or using it does.

Some windows are always blocked: password managers, password prompts, the lock screen, the desktop's panel and its own
permission dialogs, SkyTux's permission window and the Claude desktop app.

Windows you have not allowed are painted black in the pictures.

If you move the mouse while the assistant uses a window, it stops. That also works in the pauses in which it thinks about
its next step, up to ten seconds long, once it has started an application or used the mouse or keyboard. Only a
click in the window of your chat does not stop it then, because you may have to approve a step there.

After that, SkyTux refuses to take pictures, click, type or start applications until the assistant says that you have told
it to go on. SkyTux cannot check that, so to be sure, stop the assistant or, on KDE Plasma and GNOME, end the screen
sharing in the panel.

After five minutes without a request, SkyTux stops sharing the screen, mouse and keyboard, and shares them again with the
next one. It keeps sharing them if the desktop would have to ask you again.

## Install

**1. Install the packages.** On Arch, CachyOS and similar, for KDE Plasma and GNOME:

```sh
sudo pacman -S --needed python-gobject python-pillow gtk3 gst-plugins-base-libs gst-plugin-pipewire
```

For Hyprland, install these instead:

```sh
sudo pacman -S --needed python-gobject python-pillow gtk3 grim
```

**2. Get SkyTux:**

```sh
git clone https://github.com/Yusuf-Yonturk/skytux.git ~/skytux
```

**3. Add it to Claude Code:**

```sh
claude mcp add --scope user skytux --env PYTHONPATH="$HOME/skytux" -- /usr/bin/python3 -P -B -m skytux
```

For Codex and ChatGPT, use this instead:

```sh
codex mcp add skytux --env PYTHONPATH="$HOME/skytux" -- /usr/bin/python3 -P -B -m skytux
```

**4. Only on GNOME, add the Shell extension.** GNOME does not tell other programs where windows are, so SkyTux needs it:

```sh
mkdir -p ~/.local/share/gnome-shell/extensions
cp -r ~/skytux/gnome-extension ~/.local/share/gnome-shell/extensions/skytux@yusuf-yonturk.github.io
```

Log out and in again, then turn it on:

```sh
gnome-extensions enable skytux@yusuf-yonturk.github.io
```

### First use

Open the application you want to use, start a new Claude Code session and ask for something like "open Wikipedia in my
browser". The desktop asks which monitor to share, along with the mouse and keyboard. On GNOME, turn on "Allow Remote
Interaction" in that dialog. Only one monitor can be shared. Hyprland does not ask, and SkyTux works on all monitors.

The dialog can restore this choice in later sessions. If you let it, the desktop will not ask again, and the assistant
can use the applications you allowed without any further question. To pick another monitor or be asked again, delete
`~/.local/state/skytux/portal-token`. To never store it, add `SKYTUX_REMEMBER=0` after the `PYTHONPATH` value in the
command above.

### Settings

Tell the assistant to open the SkyTux settings, or run this:

```sh
cd ~/skytux && python3 -B -m skytux.settings
```

There you choose whether finished background work opens without a question and whether new versions install by themselves,
and you can remove applications from those the assistant may use without asking. Changes count at once, also for sessions
that are already running. The assistant can open this window but not see it or click in it.

The answers are in `~/.config/skytux`. Allowed applications are in the file `allowed`, one per line, with `*` for all of
them.

You can also allow applications in advance by adding their names, such as `brave-browser`, to the end of the
`claude mcp add` command. The `windows` tool shows the exact names.

### Update

Since version 0.2.0 SkyTux can keep itself up to date. If you have an older copy, update it by hand once, as shown below.

When a chat starts, SkyTux asks GitHub whether there is a newer version, and the assistant tells you the answer the first
time it uses SkyTux. The first time it also asks whether SkyTux may install new versions by itself:

- If you say yes, it does so from then on. Every change on GitHub then reaches your computer without a question, and
  SkyTux controls your mouse and keyboard, so agree only if you trust this repository that much.
- If you say no, the assistant asks you about each new version.

A new version works once you start a new chat. The first time you use it, the assistant tells you in a sentence or two what is
new, and not again after that. To change your answer, tell the assistant or use the
settings. Without a connection, SkyTux says nothing. To turn the check off, add
`SKYTUX_UPDATES=0` after the `PYTHONPATH` value in the command above.

SkyTux only installs a version if your copy is on the `main` branch and you have not changed anything in it. You can
always update by hand:

```sh
git -C ~/skytux pull --ff-only origin main
```

On GNOME, if you copied the extension, copy it again after an update, then log out and in:

```sh
cp -r ~/skytux/gnome-extension/. ~/.local/share/gnome-shell/extensions/skytux@yusuf-yonturk.github.io/
```

A link instead of the copy saves you the copying. You still have to log out and in:

```sh
rm -r ~/.local/share/gnome-shell/extensions/skytux@yusuf-yonturk.github.io
ln -s ~/skytux/gnome-extension ~/.local/share/gnome-shell/extensions/skytux@yusuf-yonturk.github.io
```

### Remove

```sh
claude mcp remove --scope user skytux
rm -r ~/skytux ~/.config/skytux ~/.local/state/skytux
rm -f ~/.local/share/applications/skytux.{desktop,svg}
rm -r ~/.local/share/gnome-shell/extensions/skytux@yusuf-yonturk.github.io   # GNOME only
```

## Risks

- In an allowed application the assistant can do whatever you can. In a browser that includes every site you are logged in
  to. It is told to ask before sending, buying, deleting or publishing, but SkyTux does not enforce this.
- Text on a web page can trick the assistant into doing something you did not ask for.
- In an allowed terminal it can run any command as you. If the assistant itself runs in that terminal or editor, it can
  also answer its own permission prompts.
- SkyTux is not a sandbox. If the assistant has other tools, such as a shell, they are not restricted.
- If a window has a transparent background, the picture shows what is behind it.
- On GNOME, while you share the screen, other programs in your session can use the extension to read window titles and type
  into the focused text field.
- By default Hyprland lets every program use the screen, mouse and keyboard without asking. There, SkyTux's own question
  is the only one.
- On Hyprland, SkyTux cannot see small pop-ups of other applications, such as tooltips. A click can land on one. Menus of
  X11 applications do not work there yet.
- Applications are recognized by the name they report, and the built-in lists of terminals and password managers are
  incomplete. Deny anything you do not want the assistant to use.

## Tools

- `windows` lists the open windows and their permissions. It shows titles only for allowed applications, and says which
  window your mouse is over.
- `open` starts an installed application, or brings it to the front. On KDE Plasma and GNOME this needs a systemd user
  session.
- `screenshot` returns one window, or the whole monitor with everything you have not allowed painted black. On Hyprland
  it returns only single windows, because menus of other applications could not be painted over. If you put
  your mouse on something in it, the assistant learns where, so you can say "click this".
- `listen` opens the box at the top of the screen and returns what you write in it. With `say` it shows the assistant's
  last answer there.
- `windows`, `open`, `screenshot` and `act` work on the hidden desktop when they are called with `background`. `finish`
  closes it, tells you that the work is done and opens the files that came out of it or asks you first, but only documents,
  pictures and the like.
- `settings` opens the window with the settings on your screen.
- `updates` carries out your answer about new versions of SkyTux.
- `act` runs up to 30 steps (`click`, `drag`, `scroll`, `type`, `key`, `wait`, `wait_stable`) and returns a new picture.
  With `note` the assistant says what the steps are for, and the pill shows it.
  Before each step it checks that the window is still in front and has not moved. In an allowed application the assistant
  can press Page Up, Page Down, Home and End without taking a picture first, and in a browser it can open a page in a new
  tab. In terminals, code editors, file managers and system settings it always has to look first.
  On KDE it can only type characters that your keyboard layout has a key for, and refuses other text.

## How it works

Input and video go through the XDG desktop portal (RemoteDesktop and ScreenCast). Frames are read from PipeWire. On KDE,
window positions come from a short KWin script that is loaded over D-Bus. Another one draws the light, the pill and the
wave while the assistant works, and unloads itself afterwards. On GNOME, they come from the extension.

The hidden desktop is a KWin without a monitor, on a message bus of its own without any services. SkyTux asks that KWin
directly for pictures and input. It can do so only because it started it, and gets no such rights on your own desktop.
Everything there runs in a `bubblewrap` box, so Stop ends all of it, even commands that were sent to the background. The box
hides your desktop's session bus and the files of the common browsers, but not your other files, and it is no protection
against a program that means harm.

Hyprland's portal does not offer mouse and keyboard, so SkyTux does not use it there. Window positions come from
Hyprland's command socket, pictures from `grim`, and input goes through a virtual mouse and keyboard. While a launcher or
the lock screen has the keyboard, SkyTux does not type. Before it acts in a window, it closes a menu you have open.

It does not need root or `uinput`. After the session ends nothing keeps running except the GNOME extension and the
applications it opened.

## Develop

```sh
python -B -m unittest discover -s tests -t .   # no desktop needed
python -B -m tests.live_check                  # uses a window of its own; asks for permission; needs python-cairo
```

## License

Copyright (C) 2026 Yusuf Yontürk. [GPL-3.0-or-later](LICENSE).

SkyTux is an independent project and is not affiliated with Anthropic, OpenAI, KDE or GNOME.
