"""Try the real server on a window of our own. Run it by hand: python -B -m tests.live_check

KDE asks for permission once. Do not touch the mouse until it prints the result.
"""

import base64
import io
import json
import subprocess
import sys
import time

APP = "kwinpilot-live-check"
WINDOW = """
import json, sys, gi
gi.require_version("Gtk", "3.0"); gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk
GLib.set_prgname(sys.argv[1])
def say(**event): print(json.dumps(event), flush=True)
window = Gtk.Window(title="KWinPilot live check"); window.set_default_size(700, 500)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL); window.add(box)
entry = Gtk.Entry(); entry.connect("changed", lambda e: say(text=e.get_text())); box.pack_start(entry, False, False, 0)
area = Gtk.DrawingArea(); box.pack_start(area, True, True, 0)
area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                | Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
def draw(_, c): c.set_source_rgb(1, 0.5, 0); c.paint()
area.connect("draw", draw)
def button(_, e): say(kind=e.type.value_nick, button=e.button, x=e.x_root, y=e.y_root)
area.connect("button-press-event", button); area.connect("button-release-event", button)
area.connect("scroll-event", lambda _, e: say(scroll=e.get_scroll_deltas()[2]))
window.connect("destroy", Gtk.main_quit); window.show_all(); entry.grab_focus(); Gtk.main()
"""


def main():
    from PIL import Image

    server = subprocess.Popen([sys.executable, "-B", "-m", "kwinpilot", APP], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
    window = subprocess.Popen([sys.executable, "-c", WINDOW, APP], stdout=subprocess.PIPE, text=True)
    count = 0

    def ask(method, **params):
        nonlocal count
        count += 1
        server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": count, "method": method, "params": params}) + "\n")
        server.stdin.flush()
        return json.loads(server.stdout.readline())["result"]

    def tool(name, **arguments):
        start = time.monotonic()
        result = ask("tools/call", name=name, arguments=arguments)
        texts = [c["text"] for c in result["content"] if c["type"] == "text"]
        print(f"{name}: {time.monotonic() - start:.2f} s", texts[0][:160] if name != "windows" else "")
        assert not result.get("isError"), texts
        images = [c["data"] for c in result["content"] if c["type"] == "image"]
        return json.loads(texts[0]), images and Image.open(io.BytesIO(base64.b64decode(images[0])))

    try:
        ask("initialize")
        time.sleep(1)
        rows, _ = tool("windows")
        row = next(w for w in rows if w["app"] == APP)
        assert row["permission"] == "granted" and all("title" not in w for w in rows if w["permission"] != "granted")
        info, image = tool("screenshot", window=row["id"])
        orange = sum(n for n, (r, g, b) in image.getcolors(1 << 24) if r > 230 and 90 < g < 170 and b < 60)
        share = orange / (image.width * image.height)
        print(f"orange {share:.0%}")
        assert share > 0.6
        x, y = image.width // 2, image.height // 2
        info, _ = tool("act", image=info["image"], steps=[
            {"do": "type", "text": "Merhaba dünya, şğıİöç €"},
            {"do": "click", "x": x, "y": y},
            {"do": "scroll", "x": x, "y": y, "direction": "down", "notches": 3},
            {"do": "drag", "x": x - 100, "y": y, "to_x": x + 100, "to_y": y + 50},
        ])
        info, _ = tool("act", image=info["image"], steps=[{"do": "click", "x": x, "y": y, "count": 2},
                                                         {"do": "wait_stable", "ms": 5000}])
        for _ in range(5):
            tool("screenshot", window=row["id"])
    finally:
        window.terminate()
        events = [json.loads(line) for line in window.stdout]
        server.stdin.close()
        server.wait(10)
    text = [e["text"] for e in events if "text" in e][-1]
    scrolled = sum(e["scroll"] for e in events if "scroll" in e)
    buttons = [(e["kind"], round(e["x"]), round(e["y"])) for e in events if "kind" in e]
    print(repr(text), "scrolled", scrolled, buttons)
    assert text == "Merhaba dünya, şğıİöç €" and round(scrolled, 3) == 3
    assert any(kind == "2button-press" for kind, *_ in buttons)
    print("passed")


if __name__ == "__main__":
    main()
