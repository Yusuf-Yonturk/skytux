import base64
import io
import json
import math
import os
import time
import uuid
from dataclasses import replace
from collections import OrderedDict
from contextlib import contextmanager, nullcontext

from . import consent
from .model import Job, Stop, Taken
from .policy import EVERYTHING, is_browser, is_portal, is_shell, tier
from .view import is_turning, render, same_sample, stability_sample, top_strip

# Effects that draw windows away from where KWin says they are. The first group follows the user's own action.
_DISPLACED = frozenset(("highlightwindow", "overview", "windowview", "tileseditor", "desktopgrid", "cube", "slide"))
_MOVING = _DISPLACED | {
    "squash", "magiclamp", "maximize", "fullscreen", "windowaperture", "eyeonscreen", "zoom", "magnifier"}
_INPUT = {"click", "drag", "scroll", "type", "key"}
# Seconds wait_stable allows after an input: at least this long, for a first change, and for an animation to end.
_LOADING = 1.5, 3.0, 2.5
_CLICKED = 0.8, 1.5, 1.5
_OTHER = 0, 1.0, 1.5
_PAGE = 4.5  # a page that is still loading after this long is shown as it is
_GLIMPSE = 0.06  # seconds to wait for a frame that is only compared with the last one
_THOUGHT = 10  # seconds between two calls of the same work; it takes the user longer to read and write something new
_AGAIN = 0, 3.0, 2.5  # a call that only waits, because the last picture still showed the old page


def _text(message):
    return {"type": "text", "text": message}


def _drag_points(scene, start, end):
    # Window edges split the path into intervals with the same hit-test result.
    fractions = {0.0, 1.0}
    dx, dy = end[0] - start[0], end[1] - start[1]
    for window in scene.windows:
        if not window.shown:
            continue
        box = window.frame
        for first, last, origin, delta in ((box.x, box.x + box.width, start[0], dx),
                                            (box.y, box.y + box.height, start[1], dy)):
            if delta:
                fractions.update(t for edge in (first, last) if 0 < (t := (edge - origin) / delta) < 1)
    ordered = sorted(fractions)
    for fraction in (*ordered, *((a + b) / 2 for a, b in zip(ordered, ordered[1:]))):
        yield start[0] + fraction * dx, start[1] + fraction * dy


def _ancestors():
    """This process and those that started it, among them the one that shows the user the chat."""
    pid, found = os.getpid(), set()
    while pid > 1 and pid not in found:
        found.add(pid)
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as file:
                pid = int(file.read().rpartition(")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return found


class _TargetClosed(Stop):
    """Another picture of the same window would not help."""


class _TargetMoved(Stop):
    pass


def _layout(scene):
    return [(w.id, w.frame, w.shown, w.opacity) for w in scene.windows], scene.active


def _name_parts(name):
    """An application may call itself org.kde.kwrite in one place and kwrite in another."""
    name = name.casefold()
    return {name, name.rsplit(".", 1)[-1]} - {""}


def _harmless(note, steps):
    """The note for the user's screen, unless it gives away what is typed. That may be private."""
    typed = [step["text"].strip().casefold() for step in steps if step["do"] == "type"]
    return "" if any(len(text) > 2 and text in note.casefold() for text in typed) else note


class Pilot:
    def __init__(self, desktop, policy, consent=consent):
        self.desktop = desktop
        self.policy = policy
        self.shots = OrderedDict()
        self._last_scene = None
        self._fading = []
        self._growing = []
        self._consent = consent
        self._left = None  # where the last action left the mouse
        self._rest = None  # the same during one piece of work, until the user moves the mouse on purpose
        self._chat = _ancestors()
        self._ended = None  # when the last call was over
        self._hand = None  # the window the last action ended in, where a menu may be open on purpose
        self._settled = None  # the frame that ended the last wait, if it can serve as the result

    def begin(self):
        """Called before each call, as end is after it."""
        if self._ended is not None and time.monotonic() - self._ended > _THOUGHT:
            self._rest = None

    def end(self):
        self._ended = time.monotonic()

    def forget(self):
        """Where the mouse was does not matter any more: the user has written something, or another session moved it."""
        self._rest = None

    def _still_free(self, scene):
        """The user may also take the mouse while the assistant thinks about its next call."""
        if self._ended is None or self._rest is None or math.dist(scene.pointer, self._rest) <= 30:
            return
        under, active = scene.at(scene.pointer), scene.window(scene.active)
        # It often lies behind the other windows, so being over it is not enough.
        if under is None or under.pid not in self._chat or active is None or active.pid not in self._chat:
            raise Taken("The user moved the mouse.")
        self._rest = None  # they clicked in the chat, for example to approve this call, and can stop it there

    @contextmanager
    def _permission(self, job, window, steps=None):
        policy, app = self.policy, window.app
        kind = tier(app)
        if kind == "never" or window.pid <= 0:
            raise Stop("This application is off limits.")
        once = False
        if not policy.allows(window):
            policy.renew(self._consent.load())  # another session may have asked already
        if not policy.allows(window):
            if time.monotonic() < policy.refused.get(app, 0):
                raise Stop("The user has just refused this application.")
            with self.desktop.telling(job, "ask", app, brief=True):
                answer = self._consent.ask(job, window, kind, steps, lambda: self.desktop.raise_own(job))
            self._note_pointer()  # it only rests where the answer was
            self._rest = None
            if answer not in ("now", "app", "all"):
                policy.refused[app] = time.monotonic() + 60
                raise Stop("The user did not allow this application. Do not try another way.")
            once = answer == "now"
            if not once:
                name = EVERYTHING if answer == "all" else app
                policy.keep(name.casefold())
                self._consent.remember(name)
            # The question has to fade out, and the hand that answered it has to let go of the mouse.
            job.sleep(0.5)
            self._note_pointer()
        try:
            if once:
                policy.current = (window.id, window.pid, app)
            yield
        finally:
            policy.current = None

    def _look(self, job):
        scene = self.desktop.look(job)
        now = time.monotonic()
        self._fading = [entry for entry in self._fading if entry[0] > now]
        self._growing = [entry for entry in self._growing if entry[0] > now]
        previous = self._last_scene
        if previous is not None:
            def frames(scene):
                return {(w.id, w.pid): (w.frame.width, w.frame.height) for w in scene.windows if w.shown}

            old, new = frames(previous), frames(scene)
            self._fading.extend((now + 0.35, w, previous) for w in previous.windows
                                if w.shown and (w.id, w.pid) not in new)
            # While a window grows into place, what lies behind it shows through.
            self._growing.extend((now + 0.35, w, scene) for w in scene.windows
                                 if w.shown and not w.popup and old.get((w.id, w.pid)) != new[w.id, w.pid])
        self._last_scene = scene
        return scene

    def _show(self, job, window_id):
        """Bring the window to the front. Returns where the mouse is then, if that takes the mouse along."""
        if not self.desktop.warps:
            self.desktop.show(job, window_id)
            return None
        self._hand = None
        before = self._look(job).pointer
        rest, self._rest = self._rest, None  # should this fail, the mouse may be anywhere
        self.desktop.show(job, window_id)
        after = self._look(job).pointer
        self._rest = rest and after
        if math.dist(before, after) > 3:
            self._left = after
        return after

    def _unlocked(self, job):
        job.check()
        if self.desktop.locked(job):
            raise Stop("The screen is locked.")

    def _window(self, scene, window_id, original=None):
        target = scene.window(window_id)
        if target is None or (original is not None and target.pid != original.pid):
            raise _TargetClosed("The target window closed.")
        if not self.policy.allows(target):
            raise Stop("The target window is not allowed.")
        return target

    def windows(self, job):
        self._unlocked(job)
        windows = []
        scene = self._look(job)
        pointed = self._pointed(scene)
        for window in scene.windows:
            if window.popup or is_shell(window):
                continue
            allowed = self.policy.allows(window)
            permission = "granted" if allowed else "never" if tier(window.app) == "never" else "ask"
            row = {"id": window.id, "app": window.app, "permission": permission, "shown": window.shown}
            if allowed and window.title:
                row["title"] = window.title
            if window is pointed:
                row["pointer"] = True
            windows.append(row)
        return [_text(json.dumps(windows, ensure_ascii=True))]

    def open(self, job, app):
        with self.desktop.telling(job, "open", app):
            result = self._open(job, app)
        self._rest = self._last_scene.pointer
        return result

    def _open(self, job, app):
        self._unlocked(job)
        scene = self._look(job)
        self._still_free(scene)
        before, active = {window.id for window in scene.windows}, scene.active
        names = {part for name in self.desktop.open(job, app) for part in _name_parts(name)}
        start = time.monotonic()
        prompt = False
        while (age := time.monotonic() - start) < 10:
            job.sleep(0.1)
            scene = self._look(job)
            windows = [w for w in scene.windows if not w.popup and w.parent is None and not is_shell(w)]
            prompt = prompt or any(w.shown and w.id not in before and tier(w.app) == "never" for w in windows)
            windows = [w for w in windows if tier(w.app) != "never"]
            new = [w for w in windows if w.shown and w.id not in before]
            own = [w for w in windows if names & _name_parts(w.app)]
            found = next((w for w in reversed(new) if w in own), None)
            if found is None and new and age >= 1.5:
                found = new[-1]  # not every application reports the name in its desktop file
            if found is None:
                # Many applications that are already running only bring their window to the front.
                old = [w for w in own if w.id in before]
                front = next((w for w in old if w.id == scene.active), None)
                if front is not None and (front.id != active or age >= 1.5):
                    found = front
                elif old and age >= 3:
                    found = old[-1]
            if found is None:
                continue
            if self.desktop.warps and not self.policy.allows(found):
                return [_text("Its window is open."), *self.windows(job)]  # the mouse stays out of it
            try:
                self._show(job, found.id)
            except Taken:
                raise
            except Stop:
                job.check()  # a splash screen may not take the focus, or be gone already
                continue
            if self.policy.allows(found):
                return self._screenshot(job, found.id)
            return [_text("Its window is open."), *self.windows(job)]
        text = ("A window you may not use has appeared. The user may have to answer it first." if prompt
                else "It was started, but no window of it has appeared yet.")
        return [_text(text), *self.windows(job)]

    def _pointed(self, scene):
        """The window in which the user, and not the last action, has put the mouse."""
        if getattr(self.desktop, "alone", False):
            return None
        if self._left is not None and math.dist(scene.pointer, self._left) <= 3:
            return None
        return scene.at(scene.pointer)

    def _visible(self, window, target, scene):
        return self.policy.allows(window) if target is None else self.policy.belongs(window, target, scene)

    def _before_frame(self, job, target):
        patience = time.monotonic() + 2
        while True:
            self._unlocked(job)
            scene = self._look(job)
            now = time.monotonic()
            until = max((*(end for end, window, previous in self._fading
                           if not self._visible(window, target, previous)),
                         *(end for end, window, seen in self._growing
                           if self._visible(window, target, seen))), default=now)
            if until > now:
                job.sleep(until - now)
            elif not scene.effects & _MOVING:
                return scene
            elif now >= patience:
                raise Stop("The desktop is zoomed in, or shows its background, a window switcher or an animation.")
            else:
                job.sleep(0.05)

    def _frame(self, job, target, image_id, fixed=False, guard=None, patience=0.2):
        for _ in range(3):
            before = self._before_frame(job, target)
            current = None
            if target is not None:
                current = self._window(before, target.id, target)
                if not current.shown:
                    raise Stop("The target window was hidden.")
                if fixed and target.frame != current.frame:
                    raise _TargetMoved("The target window moved.")
            if guard is not None:
                guard(before, "before")
            image = self.desktop.picture(job, patience, current)
            after = self._look(job)
            self._unlocked(job)
            if after.effects & _MOVING:
                continue
            if current is not None:
                later = self._window(after, current.id, current)
                if not later.shown:
                    raise Stop("The target window was hidden.")
                if current.frame != later.frame:
                    if fixed:
                        raise _TargetMoved("The target window moved.")
                    continue
            if guard is not None:
                guard(after, "before")
            return render(image, self.desktop.area(current), before, after, self.policy, current, image_id)
        raise Stop("The windows kept moving.")

    def _image(self, job, target, pointed=None):
        shot, image, _ = self._frame(job, target, uuid.uuid4().hex)
        spot = None
        if pointed is not None:
            window, point = pointed
            now = self._last_scene.window(window.id)
            if now is not None and now.shown and now.frame == window.frame and shot.area.contains(point):
                spot = shot.pixel(point)
        return self._publish(shot, image, spot)

    def _publish(self, shot, image, spot=None):
        data = io.BytesIO()
        image.save(data, format="PNG")
        self.shots[shot.id] = shot
        if len(self.shots) > 8:
            self.shots.popitem(last=False)
        info = {"image": shot.id, "window": shot.target.id if shot.target else None,
                "width": shot.size[0], "height": shot.size[1]}
        if spot is not None:
            info["pointer"] = spot
        return [_text(json.dumps(info)), {"type": "image", "mimeType": "image/png",
                                         "data": base64.b64encode(data.getvalue()).decode("ascii")}]

    def screenshot(self, job, window=None):
        self._unlocked(job)
        scene = self._look(job)
        self._still_free(scene)
        found = None if window is None else self._find(scene, window)
        asked = found is not None and not self.policy.allows(found)
        with nullcontext() if found is None else self._permission(job, found):
            over = None if asked else self._pointed(scene)
            pointed = (over, scene.pointer) if over is not None and self._visible(over, found, scene) else None
            with self.desktop.telling(job, "look", found.app if found else ""):
                return self._screenshot(job, found and found.id, pointed)

    def _find(self, scene, name):
        """The window with this id, or else the frontmost one of the application with this name."""
        exact = scene.window(name)
        if exact is not None:
            return exact
        wanted = name.strip().casefold()
        named = [w for w in scene.windows if not w.popup and w.parent is None and not is_shell(w)
                 and wanted and wanted in w.app.casefold()]
        if not named:
            raise _TargetClosed("There is no such window. Call windows, or open to start an application.")
        if len({w.app for w in named}) > 1:
            raise Stop("Several applications match. Call windows and use an id.")
        return max(enumerate(named), key=lambda entry: (entry[1].id == scene.active, entry[1].shown, entry[0]))[1]

    def _connect(self, job):
        pointer = self._look(job).pointer
        if self.desktop.connect(job):
            self._rest = None
        self._unlocked(job)
        scene = self._look(job)
        # KDE's permission dialog outlives the answer for a moment and would be masked out of the first picture.
        patience = time.monotonic() + 1
        while time.monotonic() < patience and any(
                w.shown and is_portal(w.app) for w in scene.windows):
            job.sleep(0.05)
            scene = self._look(job)
        if math.dist(scene.pointer, pointer) > 3:
            self._left = scene.pointer  # the user has just answered the desktop's own question
        return scene

    def _screenshot(self, job, window, pointed=None):
        scene = self._connect(job)
        target = None
        if window is not None:
            target = self._window(scene, window)
            if not target.shown or not self.policy.belongs(scene.window(scene.active), target, scene):
                self._show(job, target.id)
                job.sleep(0.08)
        return self._image(job, target, pointed)

    def _idle_pointer(self, job):
        pointer = self._look(job).pointer
        start = still = time.monotonic()
        pause = 0.025
        while True:
            job.sleep(pause)
            now = time.monotonic()
            current = self._look(job).pointer
            if current != pointer:
                pointer, still, pause = current, now, 0.05
            elif pause == 0.025 or now - still >= 0.4:
                return pointer
            if now - start >= 8:
                raise Taken("The pointer did not stop moving.")

    def _guard(self, scene, phase, target, pointer, command, point=None, end=None):
        if scene.effects & _DISPLACED:
            raise Stop("The desktop is showing a window switcher.")
        # First, because the user may also have clicked another window or dragged this one away.
        if pointer is not None and (phase == "before" or command in ("type", "key")) and math.dist(pointer, scene.pointer) > 30:
            raise Taken("The pointer was moved by the user.")
        current = self._window(scene, target.id, target)
        if not current.shown:
            raise Stop("The target window was hidden.")
        if current.frame != target.frame:
            raise _TargetMoved("The target window moved.")
        if not self.policy.belongs(scene.window(scene.active), current, scene):
            if scene.owns(current.id, scene.active):
                raise Stop("A dialog you may not use is open over this window. Ask the user to answer it.")
            raise _TargetClosed("The target window lost focus.")
        if point is not None:
            positions = (point,) if end is None else _drag_points(scene, point, end)
            if any(not self.policy.belongs(scene.at(position), current, scene) for position in positions):
                raise Stop("Another window covers the input point.")
            if phase == "during" and not self.policy.belongs(scene.at(scene.pointer), current, scene):
                raise Stop("The pointer is over another window.")

    def _sample(self, job, target, guard):
        shot, image, mask = self._frame(job, target, "", fixed=True, guard=guard, patience=_GLIMPSE)
        self._sampled = shot, image, _layout(self._last_scene)
        self._strip = top_strip(shot, image) if is_browser(target.app) else None
        return stability_sample(image, mask)

    def _wait_stable(self, job, target, guard, baseline, ms, since, pace):
        """Wait until the window has changed and settled. Returns whether it has changed at all."""
        least, patience, moving = pace
        start = time.monotonic()
        deadline = start + ms / 1000
        if baseline is None:
            baseline = self._sample(job, target, guard)
            reaction = time.monotonic()
        else:
            reaction = None
        changed = reaction is not None
        previous = baseline
        turning = -math.inf
        still = start if reaction is None else reaction
        while time.monotonic() < deadline:
            job.sleep(min(0.1, max(0, deadline - time.monotonic())))
            if time.monotonic() >= deadline:
                break
            layout, strip = self._sampled[2], self._strip
            current = self._sample(job, target, guard)
            now = time.monotonic()
            if is_turning(strip, self._strip):
                turning = now
            if reaction is None:
                changed = not same_sample(baseline, current)
                if not changed and now - since < patience:
                    continue
                reaction = still = now
                previous = current
                continue
            if not same_sample(previous, current):
                still = now
                previous = current
                changed = True
            loading = now - turning < 0.35
            if loading and pace is not _OTHER and now - since < _PAGE:
                continue
            if now - still >= 0.35 and now - since >= least:
                if layout == self._sampled[2]:
                    self._settled = self._sampled
                break
            if now - reaction >= moving:
                break
        return changed

    def _settle(self, job, target, guard, baseline, ms, since, pace, follow):
        """Wait for the result of the last input. With follow, the window may move or change its size meanwhile."""
        deadline = time.monotonic() + ms / 1000
        while True:
            try:
                return self._wait_stable(job, target(), guard, baseline, ms, since, pace)
            except _TargetMoved:
                if follow is None:
                    raise
                follow()
                baseline = None
                ms = (deadline - time.monotonic()) * 1000
                if ms <= 0:
                    return True
                job.sleep(0.05)

    def act_unseen(self, job, window, steps, note=""):
        """Do steps that need no picture, which saves the assistant a turn."""
        self.policy.check_steps(steps)
        self._unlocked(job)
        scene = self._look(job)
        self._still_free(scene)
        found = self._find(scene, window)
        self.policy.check_unseen(found.app, steps)
        with self._permission(job, found, steps), self.desktop.glowing(job, found.app, _harmless(note, steps)):
            scene = self._connect(job)
            if scene.active != found.id:
                self._show(job, found.id)
            scene = self._before_frame(job, found)
            target = self._window(scene, found.id, found)
            if any(s["do"] in _INPUT for s in steps) and any(
                    w.popup and w.shown and w.pid == target.pid for w in scene.windows):
                raise Stop("A menu is open in this window. Take a screenshot first.")
            return self._act(job, target, steps, [(None, None)] * len(steps), unseen=True)

    def act(self, job, image, steps, note=""):
        shot = self.shots.get(image)
        if shot is None or shot.target is None:
            raise Stop("Use a recent single-window screenshot for actions.")
        self.policy.check_steps(steps)
        points = []
        for i, step in enumerate(steps, 1):
            try:
                point = shot.logical(step["x"], step["y"]) if "x" in step else None
                end = shot.logical(step["to_x"], step["to_y"]) if "to_x" in step else None
            except Stop as error:
                raise Stop(f"Invalid step {i}. {error}") from None
            points.append((point, end))
        with self._permission(job, shot.target, steps), self.desktop.glowing(
                job, shot.target.app, _harmless(note, steps)):
            return self._act(job, shot.target, steps, points)

    def _act(self, job, target, steps, points, unseen=False):
        n = len(steps)
        partial = False
        i, command = 1, steps[0]["do"]
        self._settled = None
        try:
            self._unlocked(job)
            if self.desktop.connect(job):
                self._rest = None  # the desktop may have asked the user, who needs the mouse for the answer
            self._still_free(self._look(job))  # they may be leaving the chat right now
            pointer = self._idle_pointer(job)
            scene = self._look(job)
            self._still_free(scene)
            current = self._window(scene, target.id, target)
            self._unlocked(job)
            away = False
            if self.desktop.warps:
                # A menu of another application may be open, or a panel may have the keyboard. Only a menu that the
                # assistant has opened itself may stay.
                if unseen or scene.active is None or self._hand != target.id or self._left is None or math.dist(pointer, self._left) > 3:
                    self.desktop.clear(job)
                    scene = self._look(job)
                    current = self._window(scene, target.id, target)
                away = not self.policy.belongs(scene.at(scene.pointer), current, scene)
                self._hand = target.id
            if away or not current.shown or not self.policy.belongs(scene.window(scene.active), current, scene):
                pointer = self._show(job, target.id) or pointer
                self._hand = target.id
                self._before_frame(job, target)  # showing it may slide to another desktop
            baseline = None
            since, pace = time.monotonic(), _OTHER
            for i, (step, (point, end)) in enumerate(zip(steps, points), 1):
                command = step["do"]
                partial = False
                self._settled = None
                self._unlocked(job)

                # With no input left, a moving mouse is no reason to withhold the result.
                more = any(s["do"] in _INPUT for s in steps[i - 1:])
                expected = pointer if more else None

                def guard(scene, phase):
                    job.check()
                    self._guard(scene, phase, target, expected, command, point, end)
                    if unseen and command in _INPUT:
                        front = scene.window(scene.active)
                        if target.parent is not None or front is None or (front.id != target.id and not front.popup):
                            raise Stop("A dialog is open in this window.")

                def follow():
                    nonlocal target
                    target = self._window(self._look(job), target.id, target)

                try:
                    guard(self._look(job), "before")
                except _TargetMoved:
                    if more:
                        raise  # the coordinates of the remaining steps are wrong now
                    follow()
                    baseline = None
                except _TargetClosed:
                    if more:
                        raise
                    break  # nothing is left to send, so what took its place is the result
                self.desktop.tell(command, point=point)
                if command in _INPUT:
                    baseline = None
                    for upcoming in steps[i:]:
                        if upcoming["do"] in _INPUT:
                            break
                        if upcoming["do"] == "wait_stable" or not any(s["do"] in _INPUT for s in steps[i:]):
                            baseline = self._sample(job, target, guard)
                            break

                    def input_guard(scene, phase):
                        nonlocal partial
                        guard(scene, phase)
                        partial = True

                    try:
                        self._input(job, step, point, end, input_guard)
                    except Taken:
                        self._left = self._hand = None
                        raise
                    except Stop:
                        if partial and point is not None:
                            self._note_pointer()
                        raise
                    if unseen and command == "key" and any(s["do"] == "type" for s in steps[i:]):
                        self._await_tab(job, target)
                    if point is not None:
                        pointer = self._left = point if end is None else end
                    # After these a page may load: the first change is often only a closing menu, and the old
                    # page then stands still until the server answers.
                    since = time.monotonic()
                    pace = (_LOADING if command == "key" and step["key"].casefold() in ("return", "enter")
                            else _CLICKED if command == "click" else _OTHER)
                elif command == "wait" and (more or not any(s["do"] in _INPUT for s in steps[:i])):
                    job.sleep(step["ms"] / 1000)  # whether the next input can go out early, only the caller knows
                else:
                    try:
                        if not any(s["do"] in _INPUT for s in steps[:i]):
                            since, pace = time.monotonic(), _AGAIN
                            try:
                                baseline = self._sample(job, target, guard)
                            except _TargetMoved:
                                if more:
                                    raise
                                follow()
                                baseline = None
                        changed = self._settle(job, lambda: target, guard, baseline, step.get("ms", 8000), since, pace,
                                               None if more else follow)
                    except _TargetClosed:
                        if more:
                            raise
                        break
                    if changed or command == "wait_stable":
                        baseline = None
        except Stop as error:
            detail = " The step may have partially executed." if partial else ""
            self._rest = None if isinstance(error, Taken) or self._last_scene is None else self._last_scene.pointer
            stopped = f"Stopped at step {i} of {n} ({command}); {i - 1} finished. {error}{detail}"
            if isinstance(error, Taken):
                raise Taken(stopped) from None
            advice = ("Call windows to see what is open now." if isinstance(error, _TargetClosed)
                      else "Take a new screenshot before going on.")
            raise Stop(f"{stopped} {advice}") from None
        self._rest = pointer
        try:
            if command in _INPUT:
                job.sleep(0.25)  # for the menu or text it brings up
            return self._outcome(job, target)
        except Stop as error:
            raise Stop(f"All {n} steps finished. {error} Take a new screenshot before going on.") from None

    def _outcome(self, job, target):
        """A picture of the window, or of the one it opened or left behind, so that nobody has to go looking for it."""
        scene = self._look(job)
        now, active = scene.window(target.id), scene.window(scene.active)
        if active is not None and active.id != target.id and not active.popup and self.policy.allows(active):
            inside = now is not None and all(map(now.frame.contains, (
                (active.frame.x, active.frame.y),
                (active.frame.x + active.frame.width - 1, active.frame.y + active.frame.height - 1))))
            if now is None or (active.pid == target.pid and not (inside and scene.owns(target.id, active.id))):
                return self._image(job, active)
        if now is not None and now.shown and self.policy.belongs(active, now, scene):
            if self._settled is not None and not scene.effects & _MOVING:
                shot, image, layout = self._settled
                if layout == _layout(scene) and shot.target == now:
                    self._unlocked(job)
                    return self._publish(replace(shot, id=uuid.uuid4().hex), image)
            return self._image(job, target)
        return [_text("The window closed or another one is in front. These are open now."), *self.windows(job)]

    def _await_tab(self, job, target):
        """Give the new tab time to take the focus. A window without tabs opens it in another one."""
        until = time.monotonic() + 0.5
        while time.monotonic() < until:
            job.sleep(0.02)
            window = self._look(job).window(target.id)
            if window is None or window.title != target.title:
                job.sleep(0.05)
                return

    def _note_pointer(self):
        try:
            self._left = self.desktop.look(Job(1)).pointer
        except Stop:
            self._left = None

    def _input(self, job, step, point, end, guard):
        command = step["do"]
        if command == "click":
            self.desktop.click(job, point, step.get("button", "left"), step.get("count", 1), guard)
        elif command == "drag":
            self.desktop.drag(job, point, end, guard)
        elif command == "scroll":
            self.desktop.scroll(job, point, step["direction"], step["notches"], guard)
        elif command == "type":
            self.desktop.type(job, step["text"], guard)
        else:
            self.desktop.press(job, step["key"], guard)
