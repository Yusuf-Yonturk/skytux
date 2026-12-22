import os
import time

from .model import Stop


class Camera:
    def __init__(self, portal):
        self.portal = portal
        self._pipeline = self._sink = self._last = self._fd = None

    def _start(self, job):
        missing = Stop("GStreamer or its PipeWire plugin is not installed. See Install in the README.")
        try:
            import gi

            gi.require_version("Gst", "1.0")
            gi.require_version("GstVideo", "1.0")
            from gi.repository import GLib, Gst, GstVideo
        except (ImportError, ValueError):
            raise missing from None
        Gst.init(None)
        if not all(map(Gst.ElementFactory.find, ("pipewiresrc", "appsink"))):
            raise missing
        self._gst, self._video = Gst, GstVideo
        self._fd = self.portal.pipewire_fd(job)
        try:
            self._pipeline = Gst.parse_launch(
                f"pipewiresrc fd={self._fd} path={self.portal.node} always-copy=true ! "
                "video/x-raw,format=(string){BGRx,BGRA,RGBx,RGBA} ! "
                "appsink name=screen sync=false max-buffers=1 drop=true"
            )
            self._sink = self._pipeline.get_by_name("screen")
            if self._pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                raise Stop("Could not start desktop video.")
        except GLib.Error:
            self.rest()
            raise Stop("Could not start desktop video.") from None
        except BaseException:
            self.rest()
            raise

    def _pull(self, seconds):
        return self._sink.emit("try-pull-sample", max(0, int(seconds * self._gst.SECOND)))

    def picture(self, job, patience=0.2):
        """The screen as it is now. Nothing arrives while it does not change, so after patience the last frame counts."""
        job.check()
        opening = self._pipeline is None
        if opening:
            self._start(job)
        else:
            while (sample := self._pull(0)) is not None:
                job.check()
                self._last = sample

        until = time.monotonic() + (1 if opening else patience)
        while (left := until - time.monotonic()) > 0:
            job.check()
            if (sample := self._pull(min(left, job.left, 0.025))) is not None:
                self._last = sample
                break
        job.check()
        if self._last is None:
            raise Stop("Desktop video did not provide a frame.")
        return self._rgb(self._last)

    def _rgb(self, sample):
        from PIL import Image

        buffer = sample.get_buffer()
        info = self._video.VideoInfo.new_from_caps(sample.get_caps())
        planes = self._video.buffer_get_video_meta(buffer) or info
        start, stride = planes.offset[0], planes.stride[0]
        mode = "BGRX" if info.finfo.name.startswith("BGR") else "RGBX"
        mapped, data = buffer.map(self._gst.MapFlags.READ)
        if not mapped:
            raise Stop("Could not read the desktop video frame.")
        try:
            if stride < 0:
                start += (info.height - 1) * stride
            return Image.frombytes("RGB", (info.width, info.height), bytes(data.data[start:]),
                                   "raw", mode, abs(stride), -1 if stride < 0 else 1)
        finally:
            buffer.unmap(data)

    def rest(self):
        try:
            if self._pipeline is not None:
                self._pipeline.set_state(self._gst.State.NULL)
        finally:
            self._pipeline = self._sink = self._last = None
            if self._fd is not None:
                fd, self._fd = self._fd, None
                os.close(fd)
