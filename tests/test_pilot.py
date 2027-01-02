import ast
import base64
import io
import json
import os
import queue
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

from skytux import __main__, consent
from skytux.mcp import Server, _others_work, session_lock
from skytux.model import Rect, Scene, Stop, Taken, Window
from skytux.pilot import Pilot
from skytux.policy import Policy, read_shortcuts, tier
from skytux.view import render, same_sample, stability_sample

MONITOR = Rect(0, 0, 100, 80)
TARGET = Window("one", "Editor", "Allowed title", 10, Rect(0, 0, 80, 60), True)
OTHER = Window("two", "Other", "Private title", 20, Rect(30, 20, 10, 10), True)


def scene(*windows, active=TARGET.id, pointer=(5, 5)):
    return Scene(windows, active, pointer)


def rule(*apps):
    return Policy(("editor", *apps), set())


class PolicyTests(unittest.TestCase):
    def test_exact_allowlist_and_pid(self):
        policy = rule()
        self.assertTrue(policy.allows(TARGET))
        for window in (replace(TARGET, app="Editor Extra"), replace(TARGET, pid=0),
                       replace(TARGET, pid=-1), None):
            self.assertFalse(policy.allows(window))

    def test_blocklist_takes_priority(self):
        names = (
            "konsole yakuake kitty alacritty foot wezterm ghostty xterm rxvt ptyxis terminal terminator "
            "tilix blackbox gnome.console kgx st cosmicterm warp tabby keepass bitwarden 1password "
            "enpass lastpass kwallet seahorse secrets askpass pinentry gcr polkit xdg-desktop-portal "
            "kscreenlocker kdesu ksmserver kcmshell systemsettings kded krunner plasmashell anthropic claude"
        ).split() + ["Proton Pass", "org.kde.kWalletD6", "org.keepassxc.KeePassXC",
                     "org.gnupg.pinentry-qt", "org.ANTHROPIC.claude"]
        policy = rule(*names, "Stellar", "Footage")
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(policy.allows(replace(TARGET, app=name)), tier(name) != "never")
        for name in ("Stellar", "Footage"):
            self.assertTrue(policy.allows(replace(TARGET, app=name)))
        self.assertFalse(any(rule("*").allows(replace(TARGET, app=name)) for name in names if tier(name) == "never"))

    def test_tiers(self):
        for kind, names in {
            "plain": ("brave-browser", "org.kde.okular", "org.kde.kwrite", "Footage", "vlc"),
            "risky": ("org.kde.konsole", "Alacritty", "org.wezfurlong.wezterm", "com.system76.CosmicTerm",
                     "code-oss", "qterminal", "cool-retro-term", "org.gnome.Builder", "org.kde.dolphin", "org.kde.kate", "Antigravity IDE", "systemsettings", "org.kde.krunner", "xterm", "gnome-terminal-server"),
            "never": ("plasmashell", "kwalletd6", "org.kde.ksecretd", "gnome-shell", "org.gnome.Shell.Extensions", "org.kde.secretprompter", "ksshaskpass", "QtPass", "org.keepassxc.KeePassXC", "com.anthropic.Claude", "skytux", "kwin_wayland",
                      "org.freedesktop.impl.portal.desktop.kde", "xdg-desktop-portal-gnome", "Proton Pass", "", " "),
        }.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(tier(name), kind)

    def test_belongs(self):
        popup = replace(OTHER, pid=10, popup=True)
        parent = replace(TARGET, id="parent", parent=TARGET.id)
        dialog = replace(TARGET, id="dialog", parent=parent.id)
        unrelated = replace(TARGET, id="unrelated")
        blocked = replace(popup, id="blocked", app="pinentry")
        foreign = replace(dialog, id="foreign", pid=20)
        cycle = replace(dialog, id="cycle", parent="cycle")
        context = scene(TARGET, popup, parent, dialog, unrelated, blocked, foreign, cycle)
        policy = rule()
        for window in (TARGET, popup, parent, dialog):
            self.assertTrue(policy.belongs(window, TARGET, context))
        for window in (None, unrelated, blocked, foreign, cycle, replace(dialog, app="Other")):
            self.assertFalse(policy.belongs(window, TARGET, context))

    def test_step_fields_types_and_bounds(self):
        click = {"do": "click", "x": 3, "y": 5}
        good = [
            click, {**click, "button": "right", "count": 3},
            {"do": "drag", "x": 0, "y": 0, "to_x": 7, "to_y": 8},
            {"do": "scroll", "x": 0, "y": 1, "direction": "left", "notches": 50},
            {"do": "type", "text": "a" * 2000},
            {"do": "type", "text": "a\u00a0👩\u200d💻"},
            {"do": "wait", "ms": 0}, {"do": "wait", "ms": 10000},
            {"do": "wait_stable", "ms": 200}, {"do": "wait_stable", "ms": 15000},
        ]
        policy = rule()
        policy.check_steps(good)
        policy.check_steps([click] * 30)
        for invalid in ([], [click] * 31, (click,), {}, [None], [{"do": []}]):
            with self.subTest(invalid=invalid), self.assertRaises(Stop):
                policy.check_steps(invalid)
        bad = [
            {"do": "open"}, {"do": "click", "x": 2}, {**click, "z": 2},
            {**click, "x": True}, {**click, "y": 1.25}, {**click, "x": -1},
            {**click, "count": True}, {**click, "count": 0}, {**click, "count": 4},
            {**click, "button": "back"}, {**good[2], "to_x": -1},
            {**good[3], "direction": "diagonal"}, {**good[3], "notches": 51}, {**good[3], "notches": 0},
            *({"do": "type", "text": value} for value in
              ("", False, "\n", "\x1f", "\x7f", "\u009f", "\ud800", "\u202e", "a" * 2001)),
            {"do": "wait", "ms": -1}, {"do": "wait", "ms": 10001}, {"do": "wait", "ms": True},
            {"do": "wait_stable", "ms": 199}, {"do": "wait_stable", "ms": 15001},
        ]
        for invalid in bad:
            with self.subTest(invalid=invalid), self.assertRaisesRegex(Stop, "Invalid step 2"):
                policy.check_steps([click, invalid])

    def test_keys_and_global_shortcuts(self):
        with (tempfile.TemporaryDirectory(dir=".") as config,
              patch.dict(os.environ, {"XDG_CONFIG_HOME": config})):
            Path(config, "kglobalshortcutsrc").write_text(
                "[kwin]\nOne=Ctrl+F9\\tMeta+F9,none,Description\nBroken=Ctrl+q\n"
                "Two=Shift+Esc\\tCtrl+PgUp\\tShift+PgDown\\tShift+Del\\tShift+Enter,Ctrl+b,Description\n"
                "Three=Alt+Left\\tBad+q\\tCtrl+Shift+a,none,Description\n", encoding="utf-8"
            )
            shortcuts = read_shortcuts()
        self.assertIn((frozenset({"super"}), "f9"), shortcuts)
        for key in ("super+a", "ctrl+F2", "alt+F3", "F12", "shift+F12", "alt+a", "alt+Up",
                    "ctrl+alt+Right", "ctrl+Escape", "ctrl+Tab", "ctrl+`", "ctrl+space",
                    "shift+Escape", "ctrl+Page_Up", "shift+Page_Down", "shift+Delete", "shift+Return",
                    "alt+Left", "shift+ctrl+a", "not-a-key", "", "\ud800", False):
            with self.subTest(key=key), self.assertRaises(Stop):
                Policy(["editor"], shortcuts).check_steps([{"do": "key", "key": key}])
        for key in ("ctrl+q", "ctrl+b", "alt+Right", "F2", "ctrl+a", "shift+Left"):
            Policy(["editor"], shortcuts).check_steps([{"do": "key", "key": key}])
        rule().check_steps([{"do": "key", "key": "alt+Left"}])


class ViewTests(unittest.TestCase):
    def render(self, before, after=None, target=None):
        source = Image.new("RGB", (100, 80), "white")
        return render(source, MONITOR, before, after or before, rule(), target, "a")

    def test_stack_opacity_shell_and_target(self):
        shell = replace(OTHER, id="shell", app="org.kde.plasmashell", frame=MONITOR)
        translucent = replace(TARGET, opacity=0.8)
        data = scene(shell, OTHER, translucent)
        _, image, _ = self.render(data)
        self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(image.getpixel((35, 25)), (0, 0, 0))
        self.assertEqual(image.getpixel((90, 70)), (0, 0, 0))
        _, opaque, _ = self.render(scene(shell, OTHER, TARGET))
        self.assertEqual(opaque.getpixel((35, 25)), (255, 255, 255))
        _, covered, _ = self.render(scene(TARGET, OTHER))
        self.assertEqual(covered.getpixel((35, 25)), (0, 0, 0))
        editor = replace(OTHER, app="Editor")
        popup = replace(OTHER, id="popup", popup=True, pid=TARGET.pid, frame=Rect(52, 12, 10, 10))
        _, focused, _ = self.render(scene(TARGET, editor, popup), target=TARGET)
        self.assertEqual(focused.size, (80, 60))
        self.assertEqual(focused.getpixel((35, 25)), (0, 0, 0))
        self.assertEqual(focused.getpixel((55, 15)), (255, 255, 255))

    def test_moving_denied_window_masks_swept_rectangle(self):
        end = replace(OTHER, frame=Rect(60, 40, 10, 10))
        _, image, _ = self.render(scene(TARGET, OTHER), scene(TARGET, end), TARGET)
        for point in ((35, 25), (48, 35), (60, 20), (69, 49)):
            self.assertEqual(image.getpixel(point), (0, 0, 0))
        self.assertEqual(image.getpixel((70, 49)), (255, 255, 255))
        _, after, _ = self.render(scene(TARGET, OTHER), scene(TARGET), TARGET)
        self.assertEqual(after.getpixel((35, 25)), (0, 0, 0))

    def test_coordinate_round_trip_scaled_shifted_crop(self):
        monitor = Rect(-150, 73, 1720, 87)
        target = replace(TARGET, frame=Rect(-109, 78, 1647, 63))
        for scale in (1, 1.25, 1.5):
            with self.subTest(scale=scale):
                size = (round(monitor.width * scale), round(monitor.height * scale))
                data = scene(target)
                source = Image.new("RGB", size, "white")
                shot, image, mask = render(source, monitor, data, data, rule(), target, "a")
                self.assertEqual(image.width, 1600)
                self.assertEqual(mask.getextrema(), (255, 255))
                for x, y in ((0, 0), (3, 5), (397, 19), (image.width - 1, image.height - 1)):
                    point = shot.logical(x, y)
                    self.assertTrue(target.frame.contains(point))
                    self.assertEqual(shot.pixel(point), (x, y))
                for point in ((-1, 0), (image.width, 0), (0, image.height)):
                    with self.assertRaises(Stop):
                        shot.logical(*point)
        tiny = replace(TARGET, frame=Rect(9, 13, 1, 1))
        shot, small, _ = self.render(scene(tiny), target=tiny)
        self.assertEqual(small.size, (1, 1))
        self.assertTrue(tiny.frame.contains(shot.logical(0, 0)))

    def test_reduction_keeps_partially_masked_pixels_black(self):
        monitor = Rect(0, 0, 3200, 20)
        target = replace(TARGET, frame=monitor)
        blocked = replace(OTHER, frame=Rect(101, 6, 1, 1))
        data = scene(target, blocked)
        source = Image.new("RGB", (3200, 20), "white")
        _, image, _ = render(source, monitor, data, data, rule(), target, "a")
        self.assertEqual(image.getpixel((50, 3)), (0, 0, 0))
        self.assertEqual(image.getpixel((51, 3)), (255, 255, 255))

    def test_stability_threshold_ignores_mask_only(self):
        size = (160, 100)
        original = Image.new("L", size)
        mask = Image.new("L", size, 255)
        changed = original.copy()
        changed.paste(13, (0, 0, 79, 1))
        baseline = stability_sample(original, mask)
        self.assertTrue(same_sample(baseline, stability_sample(changed, mask)))
        changed.putpixel((79, 0), 13)
        self.assertFalse(same_sample(baseline, stability_sample(changed, mask)))
        changed.paste(12, (0, 0, 160, 1))
        self.assertTrue(same_sample(baseline, stability_sample(changed, mask)))
        changed.paste(255, (0, 0, 160, 1))
        mask.paste(0, (0, 0, 160, 1))
        self.assertTrue(same_sample(baseline, stability_sample(changed, mask)))


class Clock:
    def __init__(self):
        self.now = 0.0
        self.on_sleep = None

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(seconds)

    def check(self):
        pass


class Desktop:
    monitor = MONITOR

    def __init__(self):
        self.windows = (TARGET,)
        self.active = TARGET.id
        self.pointer = (5, 5)
        self.is_locked = False
        self.usable = True
        self.trace = []
        self.lit = 0
        self.told = []
        self.picture_hook = None
        self.during_hook = None
        self.effects = frozenset()
        self.warps = False
        self.opens = ()
        self.open_hook = lambda: None

    def look(self, job):
        job.check()
        return replace(scene(*self.windows, active=self.active, pointer=self.pointer), effects=self.effects)

    def connect(self, job):
        self.trace.append("connect")

    def show(self, job, window_id):
        self.trace.append("show")
        self.windows = tuple(replace(w, shown=True) if w.id == window_id else w for w in self.windows)
        self.active = window_id

    def open(self, job, name):
        self.trace.append(("open", name))
        self.windows += self.opens
        self.open_hook()
        return (name,)

    def area(self, window):
        return self.monitor

    def picture(self, job, patience=0.2, window=None):
        self.trace.append("picture")
        shade = self.picture_hook() if self.picture_hook else 230
        return Image.new("RGB", (100, 80), (shade,) * 3)

    def locked(self, job):
        return self.is_locked

    def glowing(self, job, app=None, note=""):
        self.lit += 1
        self.told.append(("glow", app, note))
        return nullcontext()

    def telling(self, job, doing, app, brief=False):
        self.told.append((doing, app))
        return nullcontext()

    def tell(self, doing, app=None, mouse=True, point=None):
        self.told.append((doing, point))

    def rest(self):
        self.trace.append("rest")

    def pause(self):
        self.trace.append("pause")

    def close(self):
        self.trace.append("close")

    def _event(self, job, guard, name, details, point=None):
        guard(self.look(job), "before")
        self.trace.append((name, details))
        if point is not None:
            self.pointer = point
        if self.during_hook:
            self.during_hook()
        guard(self.look(job), "during")

    def click(self, job, point, button, count, guard):
        self._event(job, guard, "click", (button, count), point)

    def drag(self, job, start, end, guard):
        self._event(job, guard, "drag", (start, end), end)

    def scroll(self, job, point, direction, notches, guard):
        self._event(job, guard, "scroll", (direction, notches), point)

    def type(self, job, text, guard):
        self._event(job, guard, "type", text)

    def press(self, job, key, guard):
        self._event(job, guard, "key", key)


class Consent:
    """Stands in for the user and for the file of earlier answers."""

    def __init__(self):
        self.answer = None
        self.asked = []
        self.stored = set()

    def ask(self, job, window, kind, steps, raise_window):
        self.asked.append((window.app, kind, steps))
        return self.answer

    def load(self):
        return set(self.stored)

    def remember(self, app):
        self.stored.add(app.casefold())


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.consent = Consent()
        self.clock = Clock()
        self.desktop = Desktop()
        self.pilot = Pilot(self.desktop, rule(), self.consent)
        timer = patch("skytux.pilot.time", self.clock)
        timer.start()
        self.addCleanup(timer.stop)

    def shot(self, window=TARGET.id):
        content = self.pilot.screenshot(self.clock, window)
        self.assertEqual(content[1]["mimeType"], "image/png")
        return json.loads(content[0]["text"])["image"]

    def test_windows_are_not_listed_while_the_screen_is_locked(self):
        self.desktop.is_locked = True
        with self.assertRaisesRegex(Stop, "screen is locked"):
            self.pilot.windows(self.clock)
        self.desktop.is_locked = False
        self.assertTrue(json.loads(self.pilot.windows(self.clock)[0]["text"]))

    def test_windows_only_reveals_allowed_titles(self):
        self.desktop.windows = (TARGET, OTHER, replace(OTHER, id="shell", app="plasmashell"),
                                replace(OTHER, id="popup", popup=True))
        result = json.loads(self.pilot.windows(self.clock)[0]["text"])
        self.assertEqual([row["id"] for row in result], ["one", "two"])
        self.assertEqual(result[0]["title"], "Allowed title")
        self.assertEqual([row["permission"] for row in result], ["granted", "ask"])
        self.assertNotIn("title", result[1])

    def test_new_application_is_asked_about_once_and_remembered(self):
        self.desktop.windows = (OTHER,)
        self.desktop.active = OTHER.id
        self.consent.answer = "app"
        self.shot(OTHER.id)
        image = self.shot(OTHER.id)
        self.pilot.act(self.clock, image, [{"do": "type", "text": "a"}])
        self.assertEqual(self.consent.asked, [("Other", "plain", None)])
        self.assertEqual(self.consent.stored, {"other"})
        later = Pilot(self.desktop, rule(), self.consent)
        later.screenshot(self.clock, OTHER.id)
        self.assertEqual(len(self.consent.asked), 1)

    def test_open_waits_for_the_window(self):
        self.desktop.opens = (OTHER,)
        content = self.pilot.open(self.clock, "Other")
        self.assertIn("is open", content[0]["text"])
        self.assertEqual([row["permission"] for row in json.loads(content[1]["text"])], ["granted", "ask"])
        self.assertEqual((self.desktop.trace, self.desktop.active), ([("open", "Other"), "show"], OTHER.id))

    def test_open_when_nothing_or_only_a_password_prompt_appears(self):
        self.assertIn("no window of it", self.pilot.open(self.clock, "Other")[0]["text"])
        self.desktop.opens = (replace(OTHER, app="org.kde.kwalletd6"),)
        self.assertIn("may not use", self.pilot.open(self.clock, "Other")[0]["text"])
        self.assertNotIn("show", self.desktop.trace)

    def test_open_uses_the_window_of_a_running_application(self):
        editor = replace(TARGET, app="org.kde.editor")
        self.pilot.policy.allowed_apps.add("org.kde.editor")
        for active, hook, longest in ((OTHER.id, lambda: setattr(self.desktop, "active", editor.id), 1),
                                      (editor.id, lambda: None, 3), (OTHER.id, lambda: None, 5)):
            with self.subTest(active=active, longest=longest):
                self.desktop.windows, self.desktop.active, self.desktop.open_hook = (editor, OTHER), active, hook
                start = self.clock.now
                result = self.pilot.open(self.clock, "editor")
                self.assertEqual(json.loads(result[0]["text"])["window"], editor.id)
                self.assertLess(self.clock.now - start, longest)

    def test_open_prefers_the_right_window_and_survives_a_splash_screen(self):
        editor, splash = replace(TARGET, id="main", app="org.kde.editor"), replace(OTHER, id="splash", app="editor")
        self.pilot.policy.allowed_apps |= {"org.kde.editor", "other"}
        self.desktop.opens = (editor, replace(OTHER, id="unrelated"))
        self.assertEqual(json.loads(self.pilot.open(self.clock, "Editor")[0]["text"])["window"], "main")
        self.desktop.windows, self.desktop.opens = (OTHER,), (splash,)
        self.pilot._last_scene = None
        show = self.desktop.show

        def refuse(job, window_id):
            if window_id == "splash":
                self.desktop.windows = (OTHER, editor)
                raise Stop("The window did not become visible and active.")
            show(job, window_id)

        self.desktop.show = refuse
        self.assertEqual(json.loads(self.pilot.open(self.clock, "Editor")[0]["text"])["window"], "main")

    def test_refusal_shows_nothing_and_is_not_repeated_at_once(self):
        self.desktop.windows = (OTHER,)
        for asked in (1, 1):
            with self.assertRaises(Stop):
                self.shot(OTHER.id)
            self.assertEqual(len(self.consent.asked), asked)
        self.clock.sleep(61)
        with self.assertRaises(Stop):
            self.shot(OTHER.id)
        self.assertEqual(len(self.consent.asked), 2)
        self.assertEqual((self.desktop.trace, self.consent.stored), ([], set()))

    def test_this_time_covers_one_call(self):
        terminal = replace(OTHER, app="org.kde.konsole")
        self.desktop.windows = (terminal,)
        self.desktop.active = terminal.id
        self.consent.answer = "now"
        image = self.shot(terminal.id)
        steps = [{"do": "type", "text": "ls"}]
        self.pilot.act(self.clock, image, steps)
        self.assertEqual(self.consent.asked, [("org.kde.konsole", "risky", None), ("org.kde.konsole", "risky", steps)])
        self.assertFalse(self.pilot.policy.allows(terminal))
        self.assertEqual(self.consent.stored, set())
        self.consent.answer = None
        typed = self.desktop.trace.count(("type", "ls"))
        with self.assertRaises(Stop):
            self.pilot.act(self.clock, image, steps)
        self.assertEqual(self.desktop.trace.count(("type", "ls")), typed)

    def test_this_time_does_not_cover_another_window(self):
        terminal = replace(OTHER, app="konsole")
        second = replace(terminal, id="three")
        with self.pilot._permission(self.clock, TARGET):
            self.assertFalse(self.pilot.policy.allows(terminal))
        self.consent.answer = "now"
        with self.pilot._permission(self.clock, terminal):
            self.assertTrue(self.pilot.policy.allows(terminal))
            self.assertFalse(self.pilot.policy.allows(second))

    def test_always_covers_a_terminal_and_only_it(self):
        self.consent.answer = "app"
        terminal = replace(OTHER, app="konsole")
        for _ in range(2):
            with self.pilot._permission(self.clock, terminal):
                pass
        self.assertEqual((len(self.consent.asked), self.consent.stored), (1, {"konsole"}))
        self.assertFalse(self.pilot.policy.allows(OTHER))

    def test_all_applications_leaves_out_what_is_off_limits(self):
        self.consent.answer = "all"
        with self.pilot._permission(self.clock, OTHER):
            pass
        self.assertEqual(self.consent.stored, {"*"})
        self.assertTrue(self.pilot.policy.allows(replace(OTHER, app="konsole")))
        for app in ("org.keepassxc.KeePassXC", "claude", "skytux", "org.freedesktop.impl.portal.desktop.kde"):
            with self.subTest(app=app), self.assertRaisesRegex(Stop, "off limits"):
                with self.pilot._permission(self.clock, replace(OTHER, app=app)):
                    self.fail("allowed")
        self.assertEqual(len(self.consent.asked), 1)

    def test_off_limits_application_is_never_asked_about(self):
        self.consent.answer = "app"
        for app in ("org.kde.kwalletd6", "claude", "com.anthropic.Claude", "skytux", "KeePassXC", ""):
            self.desktop.windows = (replace(OTHER, app=app),)
            with self.subTest(app=app), self.assertRaisesRegex(Stop, "off limits"):
                self.shot(OTHER.id)
        self.assertEqual(self.consent.asked, [])

    def test_first_picture_waits_for_the_portal_dialog(self):
        dialog = replace(OTHER, app="org.freedesktop.impl.portal.desktop.kde")
        self.desktop.windows = (TARGET, dialog)

        def leave(_):
            self.desktop.windows = (TARGET,)

        self.clock.on_sleep = leave
        start = self.clock.now
        self.shot()
        self.assertGreaterEqual(self.clock.now - start, 0.35)

    def test_connect_before_show_and_wait_for_fade(self):
        self.desktop.windows = (replace(TARGET, shown=False), OTHER)
        self.desktop.active = OTHER.id
        self.pilot.windows(self.clock)
        self.desktop.windows = self.desktop.windows[:1]
        start = self.clock.now
        self.shot()
        self.assertEqual(self.desktop.trace, ["connect", "show", "picture"])
        self.assertGreaterEqual(self.clock.now - start, 0.35)

    def test_target_capture_waits_for_unrelated_allowed_window_to_fade(self):
        other_editor = replace(OTHER, app="Editor")
        self.desktop.windows = (TARGET, other_editor)
        self.pilot.windows(self.clock)
        self.desktop.windows = (TARGET,)
        self.pilot.windows(self.clock)
        self.shot()
        self.assertGreaterEqual(self.clock.now, 0.35)

    def test_other_motion_does_not_retry_target_motion_does(self):
        self.desktop.windows = (TARGET, OTHER)

        def moving_other():
            other = self.desktop.windows[1]
            self.desktop.windows = (TARGET, replace(other, frame=replace(other.frame, x=other.frame.x + 2)))
            return 230

        self.desktop.picture_hook = moving_other
        self.shot()
        self.assertEqual(self.desktop.trace.count("picture"), 1)

        def moving_target():
            target, other = self.desktop.windows
            self.desktop.windows = (replace(target, frame=replace(target.frame, x=target.frame.x + 2)), other)
            return 230

        self.desktop.picture_hook = moving_target
        with self.assertRaisesRegex(Stop, "kept moving"):
            self.shot()
        self.assertEqual(self.desktop.trace.count("picture"), 4)

    def test_shot_history_and_full_validation_before_input(self):
        old = self.shot()
        overview = self.shot(None)
        with self.assertRaises(Stop):
            self.pilot.act(self.clock, overview, [{"do": "wait", "ms": 0}])
        image = None
        for _ in range(7):
            image = self.shot()
        self.assertEqual(len(self.pilot.shots), 8)
        self.desktop.trace.clear()
        with self.assertRaisesRegex(Stop, "recent single-window"):
            self.pilot.act(self.clock, old, [{"do": "wait", "ms": 0}])
        for last in ({"do": "bad"}, {"do": "click", "x": 80, "y": 0}):
            with self.assertRaisesRegex(Stop, "Invalid step 2"):
                self.pilot.act(self.clock, image, [{"do": "type", "text": "a"}, last])
        self.assertEqual(self.desktop.trace, [])

    def test_input_and_new_shot(self):
        image = self.shot()
        self.desktop.active = OTHER.id
        start = self.clock.now
        result = self.pilot.act(self.clock, image, [
            {"do": "click", "x": 50, "y": 45, "button": "middle", "count": 2},
            {"do": "type", "text": "abc"},
            {"do": "drag", "x": 40, "y": 40, "to_x": 10, "to_y": 10},
            {"do": "scroll", "x": 55, "y": 49, "direction": "down", "notches": 3},
            {"do": "key", "key": "ctrl+a"},
        ])
        self.assertLessEqual(self.clock.now - start, 0.3)
        self.assertIn("show", self.desktop.trace)
        self.assertIn(("click", ("middle", 2)), self.desktop.trace)
        self.assertIn(("drag", ((40.5, 40.5), (10.5, 10.5))), self.desktop.trace)
        self.assertIn(("scroll", ("down", 3)), self.desktop.trace)
        self.assertNotEqual(json.loads(result[0]["text"])["image"], image)
        self.assertEqual(result[1]["type"], "image")

    def test_pointer_must_settle_and_has_a_limit(self):
        image = self.shot()
        start = self.clock.now

        def moves_briefly(_):
            if self.clock.now - start < 0.12:
                self.desktop.pointer = (self.desktop.pointer[0] + 1, 5)

        self.clock.on_sleep = moves_briefly
        self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])
        self.assertGreaterEqual(self.clock.now - start, 0.49)

        def always_moves(_):
            self.desktop.pointer = (self.desktop.pointer[0] + 1, 5)

        self.clock.on_sleep = always_moves
        start = self.clock.now
        with self.assertRaisesRegex(Stop, "pointer did not stop"):
            self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])
        self.assertLessEqual(self.clock.now - start, 8.05)

    def test_moving_the_mouse_between_two_calls_stops_the_work(self):
        step = [{"do": "key", "key": "a"}]

        def work(move=(5, 5), pause=4.0, looks=0):
            self.desktop.pointer = (5, 5)
            self.pilot.forget()
            image = self.shot()
            for call in range(looks + 2):
                self.pilot.begin()
                try:
                    if call == 0 or call == looks + 1:
                        self.pilot.act(self.clock, image, step)
                    else:
                        self.pilot.windows(self.clock)
                finally:
                    self.pilot.end()
                if call == 0:
                    self.desktop.pointer = move
                self.clock.now += pause

        work()
        work(move=(25, 5))  # the table shook
        work(move=(65, 5), pause=11)  # by then the user has written something new
        for looks in (0, 1, 3):
            self.desktop.trace.clear()
            with self.subTest(looks=looks), self.assertRaisesRegex(Taken, "moved the mouse"):
                work(move=(65, 5), looks=looks)
            self.assertEqual(sum(event[0] == "key" for event in self.desktop.trace), 1)

    def after_work(self):
        image = self.shot()
        self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])
        self.pilot.end()
        return image

    def test_a_move_between_calls_also_stops_what_brings_a_window_to_the_front(self):
        self.after_work()
        self.desktop.pointer = (65, 5)
        self.desktop.trace.clear()
        for call in (lambda: self.pilot.screenshot(self.clock, TARGET.id),
                     lambda: self.pilot.act_unseen(self.clock, TARGET.id, [{"do": "key", "key": "End"}])):
            with self.assertRaises(Taken):
                call()
        self.assertEqual(self.desktop.trace, [])

    def test_a_click_in_the_window_of_the_chat_does_not_stop_the_work(self):
        image = self.after_work()
        chat = replace(OTHER, id="chat", pid=os.getppid(), frame=Rect(60, 0, 30, 30))
        self.desktop.windows = (TARGET, chat)
        self.desktop.pointer = (65, 5)
        with self.assertRaises(Taken):  # it only lies there
            self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])
        self.desktop.pointer = (5, 5)
        image = self.after_work()
        self.desktop.pointer, self.desktop.active = (65, 5), chat.id
        self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])
        self.pilot.end()
        self.desktop.pointer = (5, 50)
        with self.assertRaises(Taken):  # but the next move does
            self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])

    def test_a_click_into_another_window_is_the_user_and_not_a_lost_focus(self):
        for change in ({"active": OTHER.id}, {"windows": (replace(TARGET, frame=Rect(9, 0, 80, 60)),)}):
            with self.subTest(change=change):
                self.desktop.windows, self.desktop.active, self.desktop.pointer = (TARGET, OTHER), TARGET.id, (5, 5)
                self.desktop.during_hook = None
                image = self.shot()
                self.desktop.during_hook = lambda: vars(self.desktop).update(change, pointer=(65, 5))
                with self.assertRaises(Taken):
                    self.pilot.act(self.clock, image, [{"do": "type", "text": "x"}])

    def test_a_window_that_could_not_be_shown_leaves_no_wrong_place_of_the_mouse(self):
        image = self.after_work()
        self.desktop.warps = True
        self.desktop.clear = lambda job: None
        show, tries = self.desktop.show, []

        def slow(job, window_id):
            tries.append(1)
            self.desktop.pointer = (50, 30)
            if len(tries) == 1:
                raise Stop("The window did not become visible and active.")
            show(job, window_id)

        self.desktop.show = slow
        with self.assertRaises(Stop):
            self.pilot._show(self.clock, TARGET.id)
        self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])

    def test_a_move_after_an_application_opened_or_a_step_failed_counts_too(self):
        image = self.after_work()
        self.pilot.forget()
        self.desktop.open_hook = lambda: setattr(self.desktop, "active", TARGET.id)
        self.pilot.open(self.clock, "Allowed")
        self.desktop.pointer = (65, 5)
        with self.assertRaises(Taken):
            self.pilot.screenshot(self.clock)
        self.pilot.forget()
        self.desktop.pointer = (5, 5)
        self.desktop.windows = (replace(TARGET, frame=Rect(9, 0, 80, 60)),)
        with self.assertRaisesRegex(Stop, "window moved"):
            self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])
        self.desktop.pointer = (65, 5)
        with self.assertRaises(Taken):
            self.pilot.screenshot(self.clock)

    def test_only_a_question_of_the_desktop_excuses_a_move_at_the_start_of_a_call(self):
        for asked in (False, True):
            with self.subTest(asked=asked):
                self.desktop.pointer = (5, 5)
                self.pilot.forget()
                self.after_work()

                def connect(job):
                    self.desktop.pointer = (65, 5)
                    return asked

                with patch.object(self.desktop, "connect", connect):
                    with nullcontext() if asked else self.assertRaises(Taken):
                        self.pilot.act_unseen(self.clock, TARGET.id, [{"do": "key", "key": "End"}])

    def test_leaving_the_chat_after_an_approval_does_not_stop_the_work(self):
        image = self.after_work()
        self.desktop.windows = (TARGET, replace(OTHER, id="chat", pid=os.getppid(), frame=Rect(60, 0, 30, 30)))
        self.desktop.pointer, self.desktop.active = (65, 5), "chat"
        start = self.clock.now

        def leave(_):
            if self.clock.now - start < 0.1:
                self.desktop.pointer = (45, 45)

        self.clock.on_sleep = leave
        self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])

    def test_taking_the_mouse_from_a_window_that_opens_is_not_swallowed(self):
        self.desktop.opens = (OTHER,)
        self.desktop.show = MagicMock(side_effect=Taken("The user moved the mouse."))
        with self.assertRaises(Taken):
            self.pilot.open(self.clock, "Other")

    def test_moving_the_mouse_stops_the_start_of_an_application_too(self):
        image = self.shot()
        self.pilot.begin()
        self.pilot.act(self.clock, image, [{"do": "key", "key": "a"}])
        self.pilot.end()
        self.desktop.pointer = (65, 5)
        self.pilot.begin()
        with self.assertRaises(Taken):
            self.pilot.open(self.clock, "Other")
        self.assertNotIn(("open", "Other"), self.desktop.trace)

    def test_after_the_user_took_the_mouse_nothing_moves_until_they_say_so(self):
        server = Server(lambda: self.desktop, self.pilot.policy, None, None)
        server._pilot = self.pilot
        steps = [{"do": "key", "key": "a"}]
        image = self.shot()

        def call(name, **arguments):
            params = {"name": name, "arguments": arguments}
            self.assertTrue(server._valid_call(params))
            with patch("skytux.mcp.session_lock", nullcontext), patch("skytux.mcp.Job", lambda: self.clock):
                result = server._call(params, None)
            return result.get("isError", False), result["content"][0]["text"]

        def take():
            self.desktop.during_hook = lambda: setattr(self.desktop, "pointer", (65, 5))
            failed, text = call("act", image=image, steps=steps)
            self.desktop.during_hook, self.desktop.pointer = None, (5, 5)
            self.assertTrue(failed)
            self.assertIn("go_on", text)
            self.assertNotIn("Take a new screenshot", text)

        self.assertFalse(call("act", image=image, steps=steps, go_on=True)[0])  # means nothing yet
        take()
        self.desktop.trace.clear()
        for name, arguments in (("act", {"image": image, "steps": steps}), ("open", {"app": "Other"}),
                                ("act", {"image": image, "steps": steps, "go_on": False}), ("screenshot", {})):
            failed, text = call(name, **arguments)
            self.assertTrue(failed)
            self.assertIn("go_on", text)
        self.assertEqual(self.desktop.trace, [])
        self.assertFalse(call("windows")[0])
        self.assertFalse(call("act", image=image, steps=steps, go_on=True)[0])
        self.assertFalse(call("act", image=image, steps=steps)[0])
        take()
        call("act", image=image, steps=steps, go_on=True)
        self.desktop.pointer = (65, 5)
        for go_on, stopped in ((False, True), (True, False), (False, False)):  # one word from the user is enough
            self.assertEqual(call("open", app="Other", go_on=go_on)[0], stopped)
        self.desktop.pointer = (5, 5)
        take()
        self.desktop.listen = lambda *_: "go on"  # they have said so in the box
        call("listen")
        self.assertFalse(call("act", image=image, steps=steps)[0])
        for arguments in ({"app": "x", "go_on": 1}, {"go_on": True}):
            self.assertFalse(server._valid_call({"name": "open", "arguments": arguments}))

    def test_guard_window_pointer_focus_lock_and_partial(self):
        image = self.shot()
        steps = [{"do": "wait", "ms": 100}, {"do": "key", "key": "a"}]

        def changed(change, seconds):
            if seconds >= 0.1:
                change()

        for change, message in (
            (lambda: setattr(self.desktop, "pointer", (65, 5)), "pointer was moved"),
            (lambda: setattr(self.desktop, "active", OTHER.id), "lost focus"),
            (lambda: setattr(self.desktop, "is_locked", True), "screen is locked"),
            (lambda: setattr(self.desktop, "windows", (replace(TARGET, pid=44),)), "window closed"),
            (lambda: setattr(self.desktop, "windows", (replace(TARGET, shown=False),)), "(?:hidden|moved)"),
            (lambda: setattr(self.desktop, "windows", (replace(TARGET, frame=MONITOR),)), "(?:hidden|moved)"),
        ):
            with self.subTest(reason=message):
                self.desktop.windows, self.desktop.active = (TARGET,), TARGET.id
                self.desktop.is_locked, self.desktop.pointer = False, (5, 5)
                self.clock.on_sleep = lambda seconds: changed(change, seconds)
                with self.assertRaisesRegex(Stop, f"Stopped at step 2 of 2 .*1 finished.*{message}"):
                    self.pilot.act(self.clock, image, steps)
        self.clock.on_sleep = None
        self.desktop.windows = (TARGET, OTHER)
        with self.assertRaisesRegex(Stop, "covers the input point"):
            self.pilot.act(self.clock, image, [{"do": "drag", "x": 0, "y": 25, "to_x": 50, "to_y": 25}])
        self.desktop.during_hook = lambda: setattr(self.desktop, "pointer", (65, 5))
        with self.assertRaisesRegex(Stop, "may have partially executed"):
            self.pilot.act(self.clock, image, [{"do": "type", "text": "x"}])

    def test_wait_stable_reaction_quiet_and_animation_deadlines(self):
        image = self.shot()
        steps = [{"do": "click", "x": 4, "y": 4}, {"do": "wait_stable", "ms": 9000}]
        for reaction_delay, animated, expected in ((0.25, False, 0.9), (0.25, True, 1.8), (99, False, 1.9)):
            with self.subTest(reaction=reaction_delay, animated=animated):
                start = self.clock.now
                self.desktop.trace.clear()

                def page():
                    elapsed = self.clock.now - start
                    if elapsed < reaction_delay:
                        return 40
                    return 100 if not animated or int(elapsed * 10) % 2 else 230

                self.desktop.picture_hook = page
                self.pilot.act(self.clock, image, steps)
                self.assertEqual(self.desktop.trace[:2], ["connect", "picture"])
                self.assertEqual(self.desktop.trace[2][0], "click")
                self.assertAlmostEqual(self.clock.now - start, expected, delta=0.23)
        start = self.clock.now
        self.pilot.act(self.clock, image, [{"do": "wait_stable", "ms": 200}])
        self.assertLess(self.clock.now - start, 0.25)

    def test_waiting_again_gives_a_slow_page_time(self):
        image = self.shot()
        start = self.clock.now
        self.desktop.picture_hook = lambda: 40 if self.clock.now - start < 4 else 230
        content = self.pilot.act(self.clock, image, [{"do": "click", "x": 4, "y": 4}, {"do": "wait_stable"}])
        self.assertLess(self.clock.now - start, 2.1)
        self.clock.sleep(1)
        image = json.loads(content[0]["text"])["image"]
        content = self.pilot.act(self.clock, image, [{"do": "wait_stable"}])
        picture = Image.open(io.BytesIO(base64.b64decode(content[1]["data"])))
        self.assertEqual(picture.getpixel((5, 5)), (230, 230, 230))
        self.assertLess(self.clock.now - start, 4.7)

    def test_refusal_outlives_a_lost_desktop(self):
        self.desktop.windows = (OTHER,)
        for pilot in (self.pilot, Pilot(self.desktop, self.pilot.policy, self.consent)):
            with self.assertRaises(Stop):
                pilot.screenshot(self.clock, OTHER.id)
        self.assertEqual(len(self.consent.asked), 1)

    def test_wait_before_wait_stable_is_not_added_on_top(self):
        image = self.shot()
        start = self.clock.now
        self.desktop.picture_hook = lambda: 40 if self.clock.now - start < 0.3 else 230
        self.pilot.act(self.clock, image, [{"do": "click", "x": 4, "y": 4}, {"do": "wait", "ms": 1500},
                                           {"do": "wait_stable"}])
        self.assertLess(self.clock.now - start, 2.1)

    def test_wait_stable_does_not_take_the_old_page_for_the_new_one(self):
        image = self.shot()
        start = self.clock.now

        def page():  # a menu closes, the server thinks, the page arrives
            elapsed = self.clock.now - start
            return 40 if elapsed < 0.1 else 100 if elapsed < 1.2 else 230

        self.desktop.picture_hook = page
        content = self.pilot.act(self.clock, image, [{"do": "key", "key": "Return"}, {"do": "wait_stable"}])
        picture = Image.open(io.BytesIO(base64.b64decode(content[1]["data"])))
        self.assertEqual(picture.getpixel((5, 5)), (230, 230, 230))

    def test_mouse_may_move_once_no_input_is_left(self):
        image = self.shot()

        def take_mouse(_):
            self.desktop.pointer = (70, 50)

        self.desktop.during_hook = lambda: setattr(self.clock, "on_sleep", take_mouse)
        steps = [{"do": "click", "x": 4, "y": 4}, {"do": "wait_stable"}]
        self.assertEqual(self.pilot.act(self.clock, image, steps)[1]["type"], "image")
        self.clock.on_sleep, self.desktop.pointer = None, (5, 5)
        with self.assertRaisesRegex(Taken, "moved by the user"):
            self.pilot.act(self.clock, image, [*steps, {"do": "key", "key": "a"}])
        self.assertEqual(self.desktop.lit, 2)

    def test_no_picture_while_windows_are_drawn_elsewhere(self):
        self.shot()
        self.desktop.effects = frozenset({"blur", "highlightwindow"})
        self.desktop.trace.clear()
        with self.assertRaisesRegex(Stop, "window switcher"):
            self.shot()
        self.assertNotIn("picture", self.desktop.trace)
        self.desktop.effects = frozenset({"squash"})
        self.clock.on_sleep = lambda _: setattr(self.desktop, "effects", frozenset({"blur"}))
        self.shot()

    def test_no_input_under_a_window_switcher(self):
        image = self.shot()

        def pilot_look(job, original=self.desktop.look):
            return replace(original(job), effects=frozenset({"overview"}))

        self.desktop.look = pilot_look
        with self.assertRaisesRegex(Stop, "window switcher"):
            self.pilot.act(self.clock, image, [{"do": "click", "x": 4, "y": 4}])
        self.assertFalse([event for event in self.desktop.trace if event[0] == "click"])

    def test_input_waits_until_the_desktop_has_switched(self):
        image = self.shot()
        self.desktop.windows = (replace(TARGET, shown=False),)
        show = self.desktop.show

        def slide(job, window):
            show(job, window)
            self.desktop.effects = frozenset({"slide"})
            self.clock.on_sleep = lambda _: setattr(self.desktop, "effects", frozenset())

        self.desktop.show = slide
        self.pilot.act(self.clock, image, [{"do": "click", "x": 4, "y": 4}])
        self.assertIn(("click", ("left", 1)), self.desktop.trace)

    def test_launcher_shortcuts_are_reserved(self):
        with (tempfile.TemporaryDirectory(dir=".") as config,
              patch.dict(os.environ, {"XDG_CONFIG_HOME": config})):
            Path(config, "kglobalshortcutsrc").write_text(
                "[kwin]\n_k_friendly_name=F7\n[services][x.desktop]\n_launch=Ctrl+Shift+B\\tF8\n")
            shortcuts = read_shortcuts()
        self.assertEqual(shortcuts, {(frozenset({"ctrl", "shift"}), "b"), (frozenset(), "f8")})

    def test_picture_waits_for_restored_or_resized_target(self):
        self.shot()
        for change in ({"shown": False}, {"frame": Rect(0, 0, 90, 70)}):
            self.clock.sleep(1)
            self.desktop.windows = (replace(TARGET, **change),)
            self.pilot.windows(self.clock)
            start = self.clock.now
            self.shot()
            self.assertGreaterEqual(self.clock.now - start, 0.35)

    def test_foreign_dialog_is_explained(self):
        image = self.shot()
        chooser = replace(OTHER, app="xdg-desktop-portal-kde", parent=TARGET.id, frame=Rect(60, 50, 5, 5))
        self.desktop.windows = (TARGET, chooser)
        self.desktop.show = lambda job, window: None
        self.desktop.active = chooser.id
        with self.assertRaisesRegex(Stop, "dialog you may not use"):
            self.pilot.act(self.clock, image, [{"do": "type", "text": "a"}])

    def test_own_dialog_keeps_the_focus(self):
        image = self.shot()
        self.desktop.windows = (TARGET, replace(TARGET, id="dialog", parent=TARGET.id))
        self.desktop.active = "dialog"
        self.desktop.trace.clear()
        self.pilot.act(self.clock, image, [{"do": "type", "text": "a"}])
        self.assertNotIn("show", self.desktop.trace)

    def test_new_window_points_to_the_window_list(self):
        image = self.shot()

        def opens():
            self.desktop.windows = (TARGET, replace(TARGET, id="login", frame=Rect(40, 40, 20, 20)))
            self.desktop.active = "login"

        self.desktop.during_hook = opens
        with self.assertRaisesRegex(Stop, "Call windows"):
            self.pilot.act(self.clock, image, [{"do": "click", "x": 4, "y": 4}, {"do": "wait_stable"}])

    def test_step_errors_name_the_fields(self):
        with self.assertRaisesRegex(Stop, "scroll needs direction, notches, x, y"):
            rule().check_steps([{"do": "scroll"}])
        rule().check_steps([{"do": "wait_stable"}, {"do": "key", "key": "Enter"}, {"do": "key", "key": "PageDown"}])
        with self.assertRaisesRegex(Stop, "Page_Down"):
            rule().check_steps([{"do": "key", "key": "Entre"}])

    def test_closed_window_after_last_input(self):
        image = self.shot()

        def click(job, point, button, count, guard):
            guard(self.desktop.look(job), "before")
            self.desktop.windows = ()

        self.desktop.click = click
        result = self.pilot.act(self.clock, image, [{"do": "click", "x": 2, "y": 2}])
        self.assertIn("window closed", result[0]["text"])
        self.assertEqual(result[1]["text"], "[]")

    def test_result_follows_the_window_that_took_over(self):
        image = self.shot()
        dialog = replace(TARGET, id="dialog", frame=Rect(0, 0, 90, 70), parent=TARGET.id)
        inside = replace(dialog, frame=Rect(5, 5, 10, 10))
        other = replace(OTHER, id="next")
        cases = (((TARGET, dialog), "dialog", "dialog"), ((TARGET, inside), "dialog", TARGET.id),
                 ((replace(TARGET, id="new"),), "new", "new"), ((TARGET, other), "next", None), ((other,), "next", None))
        for windows, active, shown in cases:
            for steps in ([], [{"do": "wait_stable"}]):
                with self.subTest(active=active, shown=shown, steps=steps):
                    self.desktop.windows, self.desktop.active, self.desktop.pointer = (TARGET,), TARGET.id, (5, 5)
                    self.pilot._last_scene = None

                    def change():
                        self.desktop.windows, self.desktop.active = windows, active

                    def click(job, point, button, count, guard):
                        guard(self.desktop.look(job), "before")
                        change()

                    self.desktop.click = click
                    result = self.pilot.act(self.clock, image, [{"do": "click", "x": 2, "y": 2}, *steps])
                    if shown is None:
                        self.assertEqual([part["type"] for part in result], ["text", "text"])
                    else:
                        self.assertEqual(json.loads(result[0]["text"])["window"], shown)

    def test_screenshot_by_application_name(self):
        self.desktop.windows = (TARGET, replace(TARGET, id="second"), OTHER)
        for active, found in ((TARGET.id, TARGET.id), ("second", "second"), (OTHER.id, "second")):
            self.desktop.active = active
            self.assertEqual(json.loads(self.pilot.screenshot(self.clock, "Edit")[0]["text"])["window"], found)
        for name in ("missing", " "):
            with self.assertRaisesRegex(Stop, "no such window"):
                self.shot(name)

    def test_wait_after_an_input_ends_when_the_window_has_settled(self):
        image = self.shot()
        start = self.clock.now
        self.desktop.picture_hook = lambda: 40 if self.clock.now - start < 0.3 else 230
        self.pilot.act(self.clock, image, [{"do": "click", "x": 4, "y": 4}, {"do": "wait", "ms": 5000}])
        self.assertLess(self.clock.now - start, 1.6)
        start = self.clock.now
        self.pilot.act(self.clock, image, [{"do": "wait", "ms": 5000}])
        self.assertGreaterEqual(self.clock.now - start, 5)

    def test_unseen_steps_are_limited(self):
        def key(name):
            return {"do": "key", "key": name}

        text, wait = {"do": "type", "text": "a"}, {"do": "wait_stable"}
        policy = rule()
        for app, steps in (("Editor", [key("Page_Down"), wait, key("End")]), ("Editor", [wait]),
                           ("brave-browser", [key("ctrl+t"), text, key("Return"), wait]),
                           ("org.mozilla.firefox", [key("ctrl+T"), wait, text, key("Enter")]),
                           ("brave-browser", [key("ctrl+t")]), ("org.kde.konsole", [wait])):
            policy.check_unseen(app, steps)
        click = {"do": "click", "x": 1, "y": 1}
        for app, steps in (("Editor", [key("ctrl+t"), text]), ("Editor", [text]), ("Editor", [key("Return")]),
                           ("brave-browser", [text, key("Return")]), ("brave-browser", [key("ctrl+l"), text]),
                           ("brave-browser", [key("ctrl+t"), text, key("Tab")]),
                           ("brave-browser", [key("ctrl+t"), text, click]),
                           ("brave-browser", [key("ctrl+t"), text, key("Return"), wait, text]),
                           ("brave-browser", [key("ctrl+t"), text, key("Return"), key("Return")]),
                           ("org.kde.konsole", [key("Page_Up")]), ("Editor", [click]),
                           ("brave-chat-default", [key("ctrl+t"), text]), ("Editor", [key("shift+Home")])):
            with self.subTest(app=app, steps=steps), self.assertRaisesRegex(Stop, "Take a screenshot"):
                policy.check_unseen(app, steps)

    def test_browser_goes_to_a_page_without_a_screenshot_first(self):
        browser = replace(TARGET, app="brave-browser")
        self.pilot.policy.allowed_apps.add("brave-browser")
        steps = [{"do": "key", "key": "ctrl+t"}, {"do": "type", "text": "a"}, {"do": "key", "key": "Return"}]
        self.desktop.windows, self.desktop.active = (browser, OTHER), OTHER.id
        result = self.pilot.act_unseen(self.clock, "brave", steps)
        self.assertEqual(json.loads(result[0]["text"])["window"], browser.id)
        self.assertEqual(self.desktop.lit, 1)
        self.assertLess(self.desktop.trace.index("connect"), self.desktop.trace.index("show"))
        dialog = replace(browser, id="dialog", parent=browser.id)
        self.desktop.windows, self.desktop.active = (browser, dialog), dialog.id
        self.desktop.show = lambda *_: None
        sent = []
        self.desktop.type = lambda job, text, guard: (guard(self.desktop.look(job), "before"), sent.append(text))
        for window in ("brave", dialog.id):
            with self.subTest(window=window), self.assertRaisesRegex(Stop, "dialog is open"):
                self.pilot.act_unseen(self.clock, window, steps)
        self.desktop.windows, self.desktop.active = (browser,), browser.id

        def press(job, key, guard):  # the dialog opens right after the first key
            guard(self.desktop.look(job), "before")
            self.desktop.windows, self.desktop.active = (browser, dialog), dialog.id

        self.desktop.press = press
        with self.assertRaisesRegex(Stop, "step 2 of 3.*dialog is open"):
            self.pilot.act_unseen(self.clock, "brave", steps)
        self.assertEqual(sent, [])

    def test_text_waits_for_the_new_tab(self):
        browser = replace(TARGET, app="brave-browser")
        chat = replace(browser, id="chat")
        self.pilot.policy.allowed_apps.add("brave-browser")
        steps = [{"do": "key", "key": "ctrl+t"}, {"do": "type", "text": "a"}, {"do": "key", "key": "Return"}]
        sent = []
        look = self.desktop.look

        def later(job):
            if pressed and self.clock.now - pressed[0] >= 0.15:
                change()
            return look(job)

        def new_tab():
            self.desktop.windows = (browser, replace(chat, title="New Tab"))

        def new_window():
            self.desktop.active = browser.id

        self.desktop.look = later
        self.desktop.press = lambda job, key, guard: (guard(look(job), "before"), pressed.append(self.clock.now))
        self.desktop.type = lambda job, text, guard: (guard(later(job), "before"), sent.append(self.clock.now - pressed[0]))
        for change, arrives in ((new_tab, True), (new_window, False)):
            pressed = []
            self.desktop.windows, self.desktop.active = (browser, chat), chat.id
            with self.subTest(arrives=arrives):
                if arrives:
                    self.pilot.act_unseen(self.clock, chat.id, steps)
                    self.assertTrue(0.15 <= sent.pop() < 0.4)
                else:
                    with self.assertRaisesRegex(Stop, "step 2 of 3"):
                        self.pilot.act_unseen(self.clock, chat.id, steps)
                    self.assertEqual(sent, [])
        pressed = []
        self.desktop.windows, self.desktop.active = (browser, replace(browser, id="menu", popup=True)), browser.id
        with self.assertRaisesRegex(Stop, "menu is open"):
            self.pilot.act_unseen(self.clock, browser.id, steps)
        self.assertEqual(pressed, [])

    def test_answer_counts_even_if_the_desktop_does_not_reply(self):
        self.desktop.windows = (TARGET, OTHER)
        look = self.desktop.look

        def lost(*_):
            raise Stop("The monitor layout changed.")

        def ask(*args):
            self.desktop.look = lost
            return "no"

        self.consent.ask = ask
        with self.assertRaisesRegex(Stop, "did not allow"):
            self.pilot.screenshot(self.clock, OTHER.id)
        self.desktop.look = look
        with self.assertRaisesRegex(Stop, "just refused"):
            self.pilot.screenshot(self.clock, OTHER.id)

    def test_answer_to_the_sharing_dialog_is_not_pointing(self):
        def connect(job):
            self.desktop.pointer = (40, 40)

        self.desktop.connect = connect
        self.shot()
        self.assertNotIn("pointer", json.loads(self.pilot.screenshot(self.clock, TARGET.id)[0]["text"]))

    def test_text_cursor_in_the_address_bar_is_not_a_loading_page(self):
        self.pilot.policy.allowed_apps.add("brave-browser")
        self.desktop.windows = (replace(TARGET, app="brave-browser"),)
        start = self.clock.now

        def picture(job, patience=0.2, window=None):
            image = Image.new("RGB", (100, 80), (230,) * 3)
            if int((self.clock.now - start) / 0.11) % 2:
                image.paste((0, 0, 0), (30, 5, 32, 20))
            return image

        self.desktop.picture = picture
        for step in ({"do": "type", "text": "a"}, {"do": "key", "key": "Return"}):
            image = self.shot()
            begun = self.clock.now
            self.pilot.act(self.clock, image, [step, {"do": "wait_stable"}])
            self.assertLess(self.clock.now - begun, 4)

    def test_unseen_steps_need_permission_and_no_terminal(self):
        down = [{"do": "key", "key": "Page_Down"}]
        self.desktop.windows = (TARGET, OTHER, replace(OTHER, id="three", app="org.kde.konsole"))
        self.pilot.policy.allowed_apps.add("org.kde.konsole")
        with self.assertRaisesRegex(Stop, "Take a screenshot"):
            self.pilot.act_unseen(self.clock, "konsole", down)
        with self.assertRaisesRegex(Stop, "did not allow"):
            self.pilot.act_unseen(self.clock, "other", down)
        self.assertEqual(self.consent.asked, [("Other", "plain", down)])
        self.assertEqual(self.desktop.trace, [])

    def test_pointer_is_reported_where_the_user_put_it(self):
        def shown(window=TARGET.id):
            return json.loads(self.pilot.screenshot(self.clock, window)[0]["text"]).get("pointer")

        def rows():
            return [row["id"] for row in json.loads(self.pilot.windows(self.clock)[0]["text"]) if row.get("pointer")]

        self.desktop.windows = (TARGET, OTHER)
        self.desktop.pointer = (7, 9)
        self.assertEqual((shown(), shown(None), rows()), ([7, 9], [7, 9], [TARGET.id]))
        self.pilot.act(self.clock, self.shot(), [{"do": "click", "x": 4, "y": 4}])
        self.assertEqual((shown(), rows()), (None, []))  # the assistant left it there
        self.desktop.pointer = (35, 25)  # over a window that is not allowed
        self.assertEqual((shown(), shown(None), rows()), (None, None, [OTHER.id]))
        self.desktop.pointer = (31, 21)
        self.desktop.active, self.consent.answer = OTHER.id, "app"
        self.assertIsNone(shown(OTHER.id))  # it rests where the question was answered
        self.assertIsNone(shown(OTHER.id))
        self.desktop.pointer = (36, 21)
        self.assertEqual(shown(OTHER.id), [6, 1])

    def test_pointer_the_user_moved_during_an_action_is_theirs(self):
        def shown():
            return json.loads(self.pilot.screenshot(self.clock, TARGET.id)[0]["text"]).get("pointer")

        click = {"do": "click", "x": 4, "y": 4}
        image = self.shot()

        def point_at_link():
            self.desktop.pointer = (45, 45)
            return 230

        press = self.desktop.click

        def clicked(*args):
            press(*args)
            self.desktop.picture_hook = point_at_link

        self.desktop.click = clicked
        self.pilot.act(self.clock, image, [click, {"do": "wait_stable"}])
        self.assertEqual(shown(), [45, 45])
        self.desktop.picture_hook = None

        def taken(job, point, button, count, guard):
            guard(self.desktop.look(job), "before")
            self.desktop.pointer = (60, 40)
            raise Taken("The user moved the mouse.")

        self.desktop.click = taken
        with self.assertRaisesRegex(Stop, "user moved"):
            self.pilot.act(self.clock, image, [click])
        self.assertEqual(shown(), [60, 40])

        def halfway(job, point, button, count, guard):
            guard(self.desktop.look(job), "before")
            self.desktop.pointer = (20, 20)
            raise Stop("Another window covers the input point.")

        self.desktop.click = halfway
        with self.assertRaisesRegex(Stop, "covers"):
            self.pilot.act(self.clock, image, [click])
        self.assertIsNone(shown())
        self.desktop.pointer = (30, 30)
        moved = replace(TARGET, frame=Rect(1, 0, 80, 60))
        self.desktop.windows = (moved,)
        with self.assertRaisesRegex(Stop, "window moved"):
            self.pilot.act(self.clock, image, [click])
        self.assertEqual(shown(), [29, 30])

    def test_window_that_moves_during_a_lone_wait_is_followed(self):
        image = self.shot()

        def move():
            self.desktop.windows = (replace(TARGET, frame=Rect(0, 0, 90, 60)),)
            return 230

        self.desktop.picture_hook = move
        result = self.pilot.act(self.clock, image, [{"do": "wait_stable"}])
        self.assertEqual(json.loads(result[0]["text"])["width"], 90)

    def test_act_needs_exactly_one_of_image_and_window(self):
        server = Server(lambda: self.desktop, self.pilot.policy, None, None)
        server._pilot = SimpleNamespace(desktop=self.desktop, begin=lambda: None, end=lambda: None, act=lambda job, image, steps, note: ("seen", image),
                                        act_unseen=lambda job, window, steps, note: ("unseen", window))
        for args, result in (({"image": "a", "note": "x"}, ("seen", "a")), ({"window": "b"}, ("unseen", "b")),
                             ({"image": "a", "window": "b"}, None), ({}, None)):
            call = {"name": "act", "arguments": args | {"steps": []}}
            with self.subTest(args=args):
                self.assertTrue(server._valid_call(call))
                if result is None:
                    with self.assertRaisesRegex(Stop, "either image or window"):
                        server._run_tool(call, self.clock)
                else:
                    self.assertEqual(server._run_tool(call, self.clock), result)
        for args in ({"image": 1, "steps": []}, {"image": "a"}, {"image": "a", "steps": [], "note": 1}, {"image": "a", "steps": [], "other": 1}):
            self.assertFalse(server._valid_call({"name": "act", "arguments": args}))

    def test_the_user_is_told_what_happens_and_where(self):
        steps = [{"do": "click", "x": 4, "y": 4}, {"do": "type", "text": "Secret 1"}]
        image = self.shot()
        self.desktop.told.clear()
        self.pilot.act(self.clock, image, steps, "filling in the form")
        app = self.pilot.shots[image].target.app
        point = self.pilot.shots[image].logical(4, 4)
        self.assertEqual(self.desktop.told, [("glow", app, "filling in the form"), ("click", point), ("type", None)])
        self.desktop.told.clear()
        self.pilot.act(self.clock, self.shot(), steps, "typing SECRET 1")
        self.assertIn(("glow", app, ""), self.desktop.told)
        self.assertNotIn("SECRET", str(self.desktop.told))

    def test_the_user_is_told_about_a_question_and_a_look(self):
        terminal = replace(OTHER, app="org.kde.konsole")
        self.desktop.windows = (terminal,)
        self.desktop.active = terminal.id
        self.consent.answer = "now"
        self.pilot.screenshot(self.clock, terminal.id)
        self.assertEqual(self.desktop.told, [("ask", terminal.app), ("look", terminal.app)])

    def test_listen_hands_over_what_the_user_types(self):
        server = Server(lambda: self.desktop, self.pilot.policy, None, None)
        seen, answers = [], ["open my mail", None, "", "again"]

        def listen(job, say, seconds, waiting, focus, busy):
            seen.append((say, focus))
            self.assertTrue(waiting())
            server._requests.put("x")
            self.assertFalse(waiting())  # another request ends the wait
            server._requests.get()
            return answers.pop(0)

        self.desktop.listen = listen
        with patch("skytux.mcp.session_lock", side_effect=AssertionError):  # other sessions can go on
            results = [server._call({"name": "listen", "arguments": args}, None)["content"][0]["text"]
                       for args in ({}, {"say": "Done."}, {}, {})]
        self.assertEqual(seen, [("", True), ("Done.", False), ("", False), ("", True)])
        self.assertEqual(results[0], "The user typed in the box: open my mail")
        self.assertEqual(results[1], "Nothing yet.")
        self.assertIn("closed the box", results[2])

    def test_listen_stops_sharing_the_screen_while_nobody_writes(self):
        server = Server(lambda: self.desktop, self.pilot.policy, None, None)
        self.desktop.listen = lambda job, say, seconds, waiting, focus, busy: [waiting(), waiting()] and None
        self.desktop.trace.clear()
        with patch("skytux.mcp._IDLE", -1):
            server._call({"name": "listen"}, None)
        self.assertEqual(self.desktop.trace, ["pause"])

    def test_the_next_box_takes_the_keyboard_if_the_last_one_never_opened(self):
        server = Server(lambda: self.desktop, self.pilot.policy, None, None)
        seen = []

        def listen(job, say, seconds, waiting, focus, busy):
            seen.append(focus)
            self.assertIs(busy, _others_work)
            if ends == "cancelled":
                job.cancelled.set()
            if ends != "typed":
                raise Stop(ends)
            return "x"

        self.desktop.listen = listen
        for ends in ("locked", "locked", "typed", "locked", "typed", "cancelled", "typed"):
            server._call({"name": "listen"}, None)
        self.assertEqual(seen, [True, True, True, False, False, False, True])

    def test_listen_takes_only_text(self):
        for args, valid in (({}, True), ({"say": "x"}, True), ({"say": 1}, False), ({"text": "x"}, False)):
            self.assertEqual(Server._valid_call({"name": "listen", "arguments": args}), valid)

    def test_settled_frame_is_the_result(self):
        steps = [{"do": "click", "x": 4, "y": 4}, {"do": "wait_stable"}]
        image = self.shot()
        shades = []
        taken = []  # pictures after the wait had ended

        def shade():
            shades.append(1)
            taken.extend([1] if self.pilot._settled else [])
            return 40 + 10 * min(len(shades), 3)

        self.desktop.picture_hook = shade
        result = self.pilot.act(self.clock, image, steps)
        settled = self.pilot._settled
        self.assertIsNotNone(settled)
        self.assertEqual(taken, [])
        picture = Image.open(io.BytesIO(base64.b64decode(result[1]["data"])))
        self.assertEqual(picture.tobytes(), settled[1].tobytes())
        self.assertIn(json.loads(result[0]["text"])["image"], self.pilot.shots)
        image = self.shot()
        shades.clear()
        look, late, used = self.desktop.look, [], []

        def change(job):  # a window that is not allowed opens just as the wait ends
            if len(shades) > 2 and self.pilot._settled and not late:
                used.append(len(shades))
                self.desktop.windows = (TARGET, OTHER)
                late.append(1)
            return look(job)

        self.desktop.look = change
        result = self.pilot.act(self.clock, image, steps)
        self.assertTrue(late)
        self.assertGreater(len(shades), used[0])
        picture = Image.open(io.BytesIO(base64.b64decode(result[1]["data"])))
        self.assertEqual(picture.getpixel((35, 25)), (0, 0, 0))

    def test_browser_page_is_awaited_while_the_tab_icon_turns(self):
        def picture(job, patience=0.2, window=None):
            age = self.clock.now - start
            image = Image.new("RGB", (100, 80), (40 if age < 0.2 else 90 if age < loaded else 230,) * 3)
            if age < loaded:
                image.paste((255, 0, 0), (int(age * 50) % 60, 2, int(age * 50) % 60 + 3, 5))
            return image

        steps = [{"do": "key", "key": "Return"}, {"do": "wait_stable"}]
        self.pilot.policy.allowed_apps.add("brave-browser")
        for app, loaded, low, high in (("brave-browser", 3, 3, 4), ("brave-browser", 99, 4.4, 5.2), ("Editor", 3, 1, 3)):
            with self.subTest(app=app, loaded=loaded):
                self.desktop.windows = (replace(TARGET, app=app),)
                start = self.clock.now
                self.desktop.picture = picture
                image = self.shot()
                start = self.clock.now
                self.pilot.act(self.clock, image, steps)
                self.assertTrue(low < self.clock.now - start < high, self.clock.now - start)

    def test_wait_between_inputs_is_kept_in_full(self):
        image = self.shot()
        times = []
        click = self.desktop.click
        self.desktop.click = lambda *args: (times.append(self.clock.now), click(*args))
        step = {"do": "click", "x": 4, "y": 4}
        self.pilot.act(self.clock, image, [step, {"do": "wait", "ms": 5000}, step])
        self.assertGreaterEqual(times[1] - times[0], 5)

    def test_wait_before_wait_stable_does_not_bring_back_the_old_page(self):
        for ms in (100, 500):
            with self.subTest(ms=ms):
                image = self.shot()
                start = self.clock.now
                self.desktop.picture_hook = lambda: 40 if self.clock.now - start < 2.5 else 230
                result = self.pilot.act(self.clock, image, [{"do": "key", "key": "Return"}, {"do": "wait", "ms": ms},
                                                            {"do": "wait_stable"}])
                self.assertGreater(self.clock.now - start, 2.5)
                picture = Image.open(io.BytesIO(base64.b64decode(result[1]["data"])))
                self.assertEqual(picture.getpixel((5, 5)), (230,) * 3)

    def test_window_may_change_its_size_after_the_last_input(self):
        for wait in ({"do": "wait", "ms": 1000}, {"do": "wait_stable"}):
            for delay in (0, 0.3):
                with self.subTest(wait=wait, delay=delay):
                    self.desktop.windows, self.desktop.picture_hook = (TARGET,), None
                    image = self.shot()
                    start = self.clock.now

                    def grow():
                        if self.clock.now - start >= delay + 0.05:
                            self.desktop.windows = (replace(TARGET, frame=Rect(0, 0, 100, 80)),)
                        return 230

                    self.desktop.picture_hook = grow
                    click = {"do": "click", "x": 4, "y": 4}
                    result = self.pilot.act(self.clock, image, [click, wait])
                    self.assertEqual(json.loads(result[0]["text"])["width"], 100)
                    self.desktop.windows = (TARGET,)
                    self.desktop.picture_hook = None
                    image, start = self.shot(), self.clock.now
                    self.desktop.picture_hook = grow
                    with self.assertRaisesRegex(Stop, "moved"):
                        self.pilot.act(self.clock, image, [click, {"do": "wait_stable"}, click])


class RpcIO:
    def __init__(self):
        self.inbox, self.outbox = queue.Queue(), queue.Queue()

    def __iter__(self):
        return iter(self.inbox.get, None)

    def write(self, line):
        self.outbox.put(json.loads(line))

    def flush(self):
        pass

    def send(self, method, request_id, params=None):
        self.inbox.put(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method,
                                   "params": {} if params is None else params}))


class MCPTests(unittest.TestCase):
    def setUp(self):
        runtime = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}))

    def test_the_lock_tells_whether_another_session_was_there(self):
        self.assertFalse(_others_work())
        for pid, others in ((1, False), (1, False), (22, True), (1, True), (1, False)):
            with patch("skytux.mcp.os.getpid", lambda: pid), session_lock() as seen:
                self.assertEqual(seen, others)
                self.assertTrue(_others_work())
            self.assertFalse(_others_work())

    def test_the_mouse_another_session_has_moved_was_not_the_user(self):
        desktop = Desktop()
        server = Server(lambda: desktop, rule(), None, None)
        steps = [{"do": "key", "key": "End"}]
        for pid, moved in ((None, False), (22, False), (None, True)):
            if pid:
                with patch("skytux.mcp.os.getpid", lambda: pid), session_lock():
                    pass
            result = server._call({"name": "act", "arguments": {"window": TARGET.id, "steps": steps}}, None)
            self.assertEqual(result.get("isError", False), moved)
            desktop.pointer = (desktop.pointer[0] + 60, 5) if desktop.pointer[0] < 60 else (5, 5)

    def start(self, factory, update=None):
        io = RpcIO()
        server = Server(factory, rule(), io, io, update)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(io.inbox.put, None)
        return io, thread

    def test_news_about_an_update_comes_once_with_the_first_result_after_it_is_there(self):
        desktop = Desktop()
        io, _ = self.start(lambda: desktop, SimpleNamespace(take=iter([None, "news", None]).__next__))
        for number, expected in enumerate(([], ["news"], [])):
            io.send("tools/call", number, {"name": "windows"})
            first, *rest = io.outbox.get(timeout=1)["result"]["content"]
            json.loads(first["text"])
            self.assertEqual([item["text"] for item in rest], expected)

    def test_answers_about_updates_do_not_touch_the_desktop(self):
        chosen = []
        io, _ = self.start(lambda: self.fail("needs no desktop"), SimpleNamespace(
            choose=lambda choice: chosen.append(choice) or "done", take=lambda: None))
        for number, arguments in enumerate(({"choice": "auto"}, {"choice": "always"}, {}, {"choice": "ask", "x": 1})):
            io.send("tools/call", number, {"name": "updates", "arguments": arguments})
        answers = [io.outbox.get(timeout=1) for _ in range(4)]
        self.assertEqual(answers[0]["result"], {"content": [{"type": "text", "text": "done"}]})
        self.assertEqual([answer["error"]["code"] for answer in answers[1:]], [-32602] * 3)
        self.assertEqual(chosen, ["auto"])

    def test_methods_bad_lines_and_error_sanitizing(self):
        class Failure(Desktop):
            def look(self, job):
                raise RuntimeError("private detail")

        desktop = Failure()
        io, _ = self.start(lambda: desktop)
        io.inbox.put("{")
        io.inbox.put("null")
        io.send("initialize", 1, {"protocolVersion": "2025-03-26"})
        io.send("ping", 2)
        io.send("ping", 3, [])
        io.send("unrecognized", 4)
        io.send("tools/list", 5)
        io.send("tools/call", 6, {"name": "windows"})
        io.send("tools/call", 7, {"name": "screenshot", "arguments": {"window": False}})
        results = [io.outbox.get(timeout=1) for _ in range(9)]
        self.assertEqual(results[0]["error"]["code"], -32700)
        self.assertEqual(results[1]["error"]["code"], -32600)
        self.assertEqual(results[2]["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", results[2]["result"]["capabilities"])
        self.assertEqual(results[3]["result"], {})
        self.assertEqual(results[4]["error"]["code"], -32602)
        self.assertEqual(results[5]["error"]["code"], -32601)
        tools = {tool["name"]: tool for tool in results[6]["result"]["tools"]}
        self.assertEqual(set(tools), {"windows", "open", "screenshot", "act", "listen", "finish", "settings", "updates"})
        for name, tool in tools.items():
            reads = name in ("windows", "screenshot")
            self.assertEqual(tool["annotations"], {"readOnlyHint": reads, "destructiveHint": not reads,
                                                   "idempotentHint": reads, "openWorldHint": True})
        self.assertEqual(results[7]["error"], {"code": -32603, "message": "RuntimeError"})
        self.assertEqual(results[8]["error"]["code"], -32602)
        self.assertEqual(desktop.trace, ["rest"])

    def test_an_idle_server_pauses_the_desktop_once_and_goes_on_with_the_next_request(self):
        desktop = Desktop()
        with patch("skytux.mcp._IDLE", 0.05):
            io, _ = self.start(lambda: desktop)
            time.sleep(0.15)
            self.assertEqual(desktop.trace, [])
            for request_id in (1, 2):
                io.send("tools/call", request_id, {"name": "windows"})
                self.assertIn("result", io.outbox.get(timeout=1))
                time.sleep(0.2)
            self.assertEqual(desktop.trace, ["rest", "pause"] * 2)

    def test_unusable_desktop_is_replaced(self):
        old, new = Desktop(), Desktop()
        old.usable = False
        desktops = iter((old, new))
        io, thread = self.start(lambda: next(desktops))
        for request_id in (1, 2):
            io.send("tools/call", request_id, {"name": "windows"})
            self.assertEqual(io.outbox.get(timeout=1)["id"], request_id)
        io.inbox.put(None)
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(old.trace, ["rest", "close"])
        self.assertEqual(new.trace, ["rest", "close"])

    def test_reader_cancels_active_request_on_notification_or_eof(self):
        for by_eof in (False, True):
            with self.subTest(by_eof=by_eof):
                started = threading.Event()

                class Blocked(Desktop):
                    def look(self, job):
                        started.set()
                        job.sleep(3)
                        return super().look(job)

                desktop = Blocked()
                io, thread = self.start(lambda: desktop)
                io.send("tools/call", "job", {"name": "windows"})
                self.assertTrue(started.wait(1))
                if by_eof:
                    io.inbox.put(None)
                else:
                    io.inbox.put(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                             "params": {"requestId": "job"}}))
                result = io.outbox.get(timeout=1)["result"]
                self.assertTrue(result["isError"])
                self.assertIn("Cancelled", result["content"][0]["text"])
                if not by_eof:
                    io.send("ping", 2)
                    self.assertEqual(io.outbox.get(timeout=1)["result"], {})
                    io.inbox.put(None)
                thread.join(1)
                self.assertFalse(thread.is_alive())
                self.assertEqual(desktop.trace, ["rest", "close"])

    def test_second_session_starts_and_only_waits_for_the_desktop(self):
        with (tempfile.TemporaryDirectory(dir=".") as runtime,
              patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime})):
            io, thread = self.start(Desktop)
            with session_lock():
                io.send("initialize", 1)
                self.assertIn("instructions", io.outbox.get(timeout=1)["result"])
                io.send("tools/call", 2, {"name": "windows"})
                self.assertIn("Another assistant", io.outbox.get(timeout=1)["result"]["content"][0]["text"])
            io.send("tools/call", 3, {"name": "windows"})
            self.assertNotIn("isError", io.outbox.get(timeout=1)["result"])
            io.inbox.put(None)
            thread.join(1)

    def test_flock_and_usage(self):
        with (tempfile.TemporaryDirectory(dir=".") as runtime,
              patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime})):
            with session_lock():
                with self.assertRaisesRegex(Stop, "Another assistant session"):
                    with session_lock():
                        self.fail("acquired the lock twice")
            with session_lock():
                self.assertTrue(Path(runtime, "skytux.lock").is_file())
        output = io.StringIO()
        with patch("sys.argv", ["skytux", "--help"]), patch("sys.stderr", output):
            self.assertEqual(__main__.main(), 2)
        self.assertTrue(output.getvalue().startswith("Usage: skytux [APP...]\n"))

    def test_answers_are_stored_privately(self):
        with (tempfile.TemporaryDirectory(dir=".") as config,
              patch.dict(os.environ, {"XDG_CONFIG_HOME": config})):
            self.assertEqual(consent.load(), set())
            consent.remember("Brave-Browser")
            consent.remember("org.kde.dolphin")
            self.assertEqual(consent.load(), {"brave-browser", "org.kde.dolphin"})
            file = Path(config, "skytux", "allowed")
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            file.write_text(file.read_text().replace("org.kde.dolphin\n", "\n"))
            self.assertEqual(consent.load(), {"brave-browser"})
            file.write_bytes(b"\xff\n")
            consent.load()

    def test_runtime_source_has_no_forbidden_imports_or_calls(self):
        banned = {"subprocess", "socket", "urllib", "http", "ctypes", "uinput"}
        calls = banned | {"exec", "eval", "system", "popen", "__import__", "ScreenShot2"}
        # Hyprland takes requests on local sockets, and grim makes its pictures. Neither reaches the network.
        local = {"hyprland.py": {"socket", "subprocess"}, "wayland.py": {"socket"},
                 "hidden.py": {"subprocess"}, "panel.py": {"subprocess"},  # the background desktop, and the bar that stops it
                 "settings.py": {"subprocess"}, "watch.py": {"subprocess"}, "note.py": {"subprocess"},  # windows of their own
                 "frost.py": {"ctypes"},  # GTK has no call for the blur behind a window
                 "update.py": {"subprocess"}}  # git asks GitHub for the latest version, the only use of the network
        source = Path(__file__).resolve().parents[1] / "skytux"
        for path in source.rglob("*.py"):
            with self.subTest(path=path.name):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                needed = local.get(path.name, set())
                for node in ast.walk(tree):
                    if (needed and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and isinstance(node.func.value, ast.Name) and node.func.value.id in needed):
                        first = ast.unparse(node.args[0])
                        if path.name == "frost.py":
                            self.assertIn(node.func.attr, {"CDLL", "pointer", "POINTER", "byref", "c_uint32", "c_char_p", "c_void_p"})
                            if node.func.attr == "CDLL":
                                self.assertIn(first, ("'libgdk-3.so.0'", "'libwayland-client.so.0'"))
                            continue
                        if path.name in ("hidden.py", "panel.py", "settings.py", "watch.py", "note.py"):
                            self.assertEqual(node.func.attr, "Popen")
                            self.assertTrue(first in ("command",)
                                            or first.startswith("[sys.executable, "), first)
                            self.assertNotIn("shell", {keyword.arg for keyword in node.keywords})
                            continue
                        self.assertIn((node.func.value.id, node.func.attr), {("socket", "socket"), ("subprocess", "run")})
                        self.assertTrue(first == "socket.AF_UNIX" or first.startswith(("['grim', ", "['git', ")), first)
                        self.assertNotIn("shell", {keyword.arg for keyword in node.keywords})
                    elif isinstance(node, ast.Import):
                        self.assertFalse({item.name.split(".")[0] for item in node.names} & (banned - needed))
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        self.assertNotIn(node.module.split(".")[0], banned)
                    elif isinstance(node, ast.Call):
                        function = node.func
                        if isinstance(function, ast.Name):
                            self.assertNotIn(function.id, calls)
                        elif isinstance(function, ast.Attribute):
                            self.assertNotIn(function.attr, calls)
                    elif path.name == "hidden.py":
                        pass  # it has a KWin of its own, and test_hidden checks that these rights stay there
                    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                        self.assertNotIn("ScreenShot2", node.value)
                        self.assertNotIn("KWIN_SCREENSHOT_NO_PERMISSION_CHECKS", node.value)


if __name__ == "__main__":
    unittest.main()
