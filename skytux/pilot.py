import base64
import io
import json
import math
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager

from . import consent
from .model import Stop
from .policy import EVERYTHING, is_portal, is_shell, tier
from .view import render, same_sample, stability_sample

# Effects that draw windows away from where KWin says they are. The first group follows the user's own action.
_DISPLACED = frozenset(("highlightwindow", "overview", "windowview", "tileseditor", "desktopgrid", "cube", "slide"))
_MOVING = _DISPLACED | {
    "squash", "magiclamp", "maximize", "fullscreen", "windowaperture", "eyeonscreen", "zoom", "magnifier"}
_INPUT = {"click", "drag", "scroll", "type", "key"}
# Seconds wait_stable allows after an input: at least this long, for a first change, and for an animation to end.
_LOADING = 1.5, 3.0, 2.5
_CLICKED = 0.8, 1.5, 1.5
_OTHER = 0, 1.0, 1.5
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


class _TargetClosed(Stop):
    """Another picture of the same window would not help."""


class Pilot:
    def __init__(self, desktop, policy, consent=consent):
        self.desktop = desktop
        self.policy = policy
        self.shots = OrderedDict()
        self._last_scene = None
        self._fading = []
        self._growing = []
        self._consent = consent

    @contextmanager
    def _permission(self, job, window, steps=None):
        policy, app = self.policy, window.app
        kind = tier(app)
        if kind == "never" or window.pid <= 0:
            raise Stop("This application is off limits.")
        once = False
        if not policy.allows(window):
            policy.allowed_apps |= self._consent.load()  # another session may have asked already
        if not policy.allows(window):
            if time.monotonic() < policy.refused.get(app, 0):
                raise Stop("The user has just refused this application.")
            answer = self._consent.ask(job, window, kind, steps)
            if answer not in ("now", "app", "all"):
                policy.refused[app] = time.monotonic() + 60
                raise Stop("The user did not allow this application. Do not try another way.")
            once = answer == "now"
            if not once:
                name = EVERYTHING if answer == "all" else app
                policy.allowed_apps.add(name.casefold())
                self._consent.remember(name)
            # The question has to fade out, and the hand that answered it has to let go of the mouse.
            job.sleep(0.5)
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
        windows = []
        for window in self._look(job).windows:
            if window.popup or is_shell(window):
                continue
            allowed = self.policy.allows(window)
            permission = "granted" if allowed else "never" if tier(window.app) == "never" else "ask"
            row = {"id": window.id, "app": window.app, "permission": permission, "shown": window.shown}
            if allowed:
                row["title"] = window.title
            windows.append(row)
        return [_text(json.dumps(windows, ensure_ascii=True))]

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

    def _frame(self, job, target, image_id, fixed=False, guard=None):
        for _ in range(3):
            before = self._before_frame(job, target)
            current = None
            if target is not None:
                current = self._window(before, target.id, target)
                if not current.shown or (fixed and target.frame != current.frame):
                    raise Stop("The target window was hidden or moved.")
            if guard is not None:
                guard(before, "before")
            image = self.desktop.picture(job)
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
                        raise Stop("The target window moved.")
                    continue
            if guard is not None:
                guard(after, "before")
            return render(image, self.desktop.monitor, before, after, self.policy, current, image_id)
        raise Stop("The windows kept moving.")

    def _image(self, job, target):
        image_id = uuid.uuid4().hex
        shot, image, _ = self._frame(job, target, image_id)
        data = io.BytesIO()
        image.save(data, format="PNG")
        self.shots[image_id] = shot
        if len(self.shots) > 8:
            self.shots.popitem(last=False)
        info = {"image": image_id, "window": shot.target.id if shot.target else None,
                "width": shot.size[0], "height": shot.size[1]}
        return [_text(json.dumps(info)), {"type": "image", "mimeType": "image/png",
                                         "data": base64.b64encode(data.getvalue()).decode("ascii")}]

    def screenshot(self, job, window=None):
        self._unlocked(job)
        if window is None:
            return self._screenshot(job, None)
        found = self._look(job).window(window)
        if found is None:
            raise _TargetClosed("The target window closed.")
        with self._permission(job, found):
            return self._screenshot(job, window)

    def _screenshot(self, job, window):
        self.desktop.connect(job)
        self._unlocked(job)
        scene = self._look(job)
        # KDE's permission dialog outlives the answer for a moment and would be masked out of the first picture.
        patience = time.monotonic() + 1
        while time.monotonic() < patience and any(
                w.shown and is_portal(w.app) for w in scene.windows):
            job.sleep(0.05)
            scene = self._look(job)
        target = None
        if window is not None:
            target = self._window(scene, window)
            if not target.shown or not self.policy.belongs(scene.window(scene.active), target, scene):
                self.desktop.show(job, target.id)
                job.sleep(0.08)
        return self._image(job, target)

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
                raise Stop("The pointer did not stop moving.")

    def _guard(self, scene, phase, target, pointer, command, point=None, end=None):
        if scene.effects & _DISPLACED:
            raise Stop("The desktop is showing a window switcher.")
        current = self._window(scene, target.id, target)
        if not current.shown or current.frame != target.frame:
            raise Stop("The target window was hidden or moved.")
        if not self.policy.belongs(scene.window(scene.active), current, scene):
            if scene.owns(current.id, scene.active):
                raise Stop("A dialog you may not use is open over this window. Ask the user to answer it.")
            raise _TargetClosed("The target window lost focus.")
        if pointer is not None and (phase == "before" or command in ("type", "key")) and math.dist(pointer, scene.pointer) > 30:
            raise Stop("The pointer was moved by the user.")
        if point is not None:
            positions = (point,) if end is None else _drag_points(scene, point, end)
            if any(not self.policy.belongs(scene.at(position), current, scene) for position in positions):
                raise Stop("Another window covers the input point.")
            if phase == "during" and not self.policy.belongs(scene.at(scene.pointer), current, scene):
                raise Stop("The pointer is over another window.")

    def _sample(self, job, target, guard):
        _, image, mask = self._frame(job, target, "", fixed=True, guard=guard)
        return stability_sample(image, mask)

    def _wait_stable(self, job, target, guard, baseline, ms, since, pace):
        least, patience, moving = pace
        start = time.monotonic()
        deadline = start + ms / 1000
        if baseline is None:
            baseline = self._sample(job, target, guard)
            reaction = time.monotonic()
        else:
            reaction = None
        previous = baseline
        still = start if reaction is None else reaction
        while time.monotonic() < deadline:
            job.sleep(min(0.1, max(0, deadline - time.monotonic())))
            if time.monotonic() >= deadline:
                return
            current = self._sample(job, target, guard)
            now = time.monotonic()
            if reaction is None:
                if same_sample(baseline, current) and now - since < patience:
                    continue
                reaction = still = now
                previous = current
                continue
            if not same_sample(previous, current):
                still = now
                previous = current
            if (now - still >= 0.35 and now - since >= least) or now - reaction >= moving:
                return

    def act(self, job, image, steps):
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
        with self._permission(job, shot.target, steps):
            return self._act(job, shot.target, steps, points)

    def _act(self, job, target, steps, points):
        n = len(steps)
        partial = False
        i, command = 1, steps[0]["do"]
        try:
            self._unlocked(job)
            pointer = self._idle_pointer(job)
            scene = self._look(job)
            current = self._window(scene, target.id, target)
            self._unlocked(job)
            if not current.shown or not self.policy.belongs(scene.window(scene.active), current, scene):
                self.desktop.show(job, target.id)
                self._before_frame(job, target)  # showing it may slide to another desktop
            baseline = None
            since, pace = time.monotonic(), _OTHER
            for i, (step, (point, end)) in enumerate(zip(steps, points), 1):
                command = step["do"]
                partial = False
                self._unlocked(job)

                # With no input left, a moving mouse is no reason to withhold the result.
                expected = pointer if any(s["do"] in _INPUT for s in steps[i - 1:]) else None

                def guard(scene, phase):
                    job.check()
                    self._guard(scene, phase, target, expected, command, point, end)

                guard(self._look(job), "before")
                if command in _INPUT:
                    baseline = None
                    for upcoming in steps[i:]:
                        if upcoming["do"] in _INPUT:
                            break
                        if upcoming["do"] == "wait_stable":
                            baseline = self._sample(job, target, guard)
                            break

                    def input_guard(scene, phase):
                        nonlocal partial
                        guard(scene, phase)
                        partial = True

                    self._input(job, step, point, end, input_guard)
                    if point is not None:
                        pointer = point if end is None else end
                    # After these a page may load: the first change is often only a closing menu, and the old
                    # page then stands still until the server answers.
                    since = time.monotonic()
                    pace = (_LOADING if command == "key" and step["key"].casefold() in ("return", "enter")
                            else _CLICKED if command == "click" else _OTHER)
                elif command == "wait":
                    job.sleep(step["ms"] / 1000)
                else:
                    if not any(s["do"] in _INPUT for s in steps[:i]):
                        baseline = self._sample(job, target, guard)
                        since, pace = time.monotonic(), _AGAIN
                    self._wait_stable(job, target, guard, baseline, step.get("ms", 8000), since, pace)
                    baseline = None
        except Stop as error:
            detail = " The step may have partially executed." if partial else ""
            advice = ("Call windows to see what is open now." if isinstance(error, _TargetClosed)
                      else "Take a new screenshot before going on.")
            raise Stop(f"Stopped at step {i} of {n} ({command}); {i - 1} finished. "
                       f"{error}{detail} {advice}") from None
        try:
            if command in _INPUT:
                job.sleep(0.25)  # for the menu or text it brings up
            return self._image(job, target)
        except _TargetClosed as error:
            return [_text(f"{error} Call windows to see what is open now.")]
        except Stop as error:
            raise Stop(f"All {n} steps finished. {error} Take a new screenshot before going on.") from None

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
