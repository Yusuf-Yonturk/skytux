import math
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw

from .model import Rect, Stop, Window
from .policy import is_shell


@dataclass(frozen=True)
class Shot:
    id: str
    target: Window | None
    size: tuple[int, int]
    area: Rect

    def logical(self, x, y):
        width, height = self.size
        if not (0 <= x < width and 0 <= y < height):
            raise Stop("Coordinates are outside the screenshot.")
        return (self.area.x + (x + 0.5) * self.area.width / width,
                self.area.y + (y + 0.5) * self.area.height / height)

    def pixel(self, point):
        if not self.area.contains(point):
            raise Stop("Point is outside the screenshot.")
        width, height = self.size
        return (min(width - 1, int((point[0] - self.area.x) * width / self.area.width)),
                min(height - 1, int((point[1] - self.area.y) * height / self.area.height)))


def _bounds(frame, monitor, size, inside=False):
    sx, sy = size[0] / monitor.width, size[1] / monitor.height
    snap = math.ceil if inside else math.floor
    end = math.floor if inside else math.ceil
    return (max(0, snap((frame.x - monitor.x) * sx)),
            max(0, snap((frame.y - monitor.y) * sy)),
            min(size[0], end((frame.x + frame.width - monitor.x) * sx)),
            min(size[1], end((frame.y + frame.height - monitor.y) * sy)))


def _draw(mask, box, color):
    x, y, right, bottom = box
    if x < right and y < bottom:
        ImageDraw.Draw(mask).rectangle((x, y, right - 1, bottom - 1), fill=color)


def _visible(policy, window, target, scene):
    return policy.allows(window) if target is None else policy.belongs(window, target, scene)


def _mask(policy, scene, target, monitor, size):
    visible = Image.new("L", size)
    blocked = Image.new("L", size)
    for window in scene.windows:
        if not window.shown:
            continue
        allowed = _visible(policy, window, target, scene)
        box = _bounds(window.frame, monitor, size, inside=allowed)
        if allowed:
            _draw(visible, box, 255)
            if window.opacity >= 1:
                _draw(blocked, box, 0)
        else:
            _draw(visible, box, 0)
            if not is_shell(window):
                _draw(blocked, box, 255)
    return ImageChops.subtract(visible, blocked)


def _combined_mask(policy, before, after, target, monitor, size):
    mask = ImageChops.darker(_mask(policy, before, target, monitor, size),
                            _mask(policy, after, target, monitor, size))
    previous = {w.id: w for w in before.windows if w.shown}
    for current in after.windows:
        old = previous.get(current.id)
        if old is None or not current.shown or old.frame == current.frame:
            continue
        if _visible(policy, old, target, before) and _visible(policy, current, target, after):
            continue
        a = _bounds(old.frame, monitor, size)
        b = _bounds(current.frame, monitor, size)
        _draw(mask, (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])), 0)
    return mask


def _resize_mask(mask, size):
    # A resampled pixel is safe only if its entire source area was visible.
    coverage = mask.convert("F").resize(size, Image.Resampling.BOX)
    return coverage.convert("L").point([0] * 255 + [255])


def render(image, monitor, before, after, policy, target, image_id):
    mask = _combined_mask(policy, before, after, target, monitor, image.size)
    if target is None:
        box = (0, 0, *image.size)
    else:
        box = _bounds(target.frame, monitor, image.size, inside=True)
    left, top, right, bottom = box
    if left >= right or top >= bottom:
        raise Stop("The window is not on the shared monitor. Ask the user to move it there.")
    sx, sy = monitor.width / image.width, monitor.height / image.height
    area = Rect(monitor.x + left * sx, monitor.y + top * sy, (right - left) * sx, (bottom - top) * sy)
    image, mask = image.crop(box), mask.crop(box)
    if max(image.size) > 1600:
        scale = 1600 / max(image.size)
        size = tuple(max(1, round(edge * scale)) for edge in image.size)
        image = image.resize(size, Image.Resampling.BOX)
        mask = _resize_mask(mask, size)
    masked = Image.composite(image, Image.new("RGB", image.size), mask)
    return Shot(image_id, target, image.size, area), masked, mask


def stability_sample(image, mask):
    size = (160, 100)
    return image.convert("L").resize(size, Image.Resampling.BOX), _resize_mask(mask, size)


def top_strip(shot, image):
    """The part of a browser window with its tabs, where an icon turns while a page is loading."""
    return image.crop((0, 0, image.width, round(90 * image.width / shot.area.width))).convert("L")


def is_turning(old, new):
    if old is None or new is None or old.size != new.size:
        return False
    changed = ImageChops.difference(old, new).point([0] * 9 + [255] * 247).getbbox()
    return changed is not None and changed[2] - changed[0] > 3  # narrower is the text cursor in the address bar


def same_sample(first, second):
    old, old_mask = first
    new, new_mask = second
    shared = ImageChops.darker(old_mask, new_mask)
    changed = ImageChops.difference(old, new).point([0] * 13 + [255] * 243)
    total = shared.histogram()[255]
    return not total or ImageChops.darker(changed, shared).histogram()[255] * 200 < total
