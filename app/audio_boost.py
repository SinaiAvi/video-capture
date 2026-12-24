"""'Even out the volume' (night mode) for the built-in player.

The sound itself always plays through Qt's normal output, untouched (an earlier version re-played processed
audio from Python, which stuttered, and a boost above 100% distorted). Qt's own volume is turned down during loud
parts (music, explosions, shouting). Quiet talking stays at the volume the user chose, so the user can set the
volume higher and loud scenes no longer jump out.

How loud each moment is comes from ffmpeg, which reads the file's sound in the background (from where you are to the
end, much faster than it plays); a timer looks the moment up. Qt can hand over the sound as it plays
(QAudioBufferOutput), but it does that on its sound thread, and Python there froze or crashed the app
(found 2026-12-24: a few times in a hundred closed players). Don't go back to it.
`Leveler` and `Loudness` have no Qt (tested on their own); `Booster` is the Qt plumbing (name kept for the player).
"""

import math
import subprocess
import threading

NO_WINDOW, BELOW_NORMAL = 0x08000000, 0x00004000


class Leveler:
    """Float32 blocks in -> a volume factor between `floor` and 1.0 (1.0 = as the user set it)."""

    def __init__(self, rate: int = 48000, channels: int = 2):
        self.rate, self.channels = rate, channels
        self.target = 0.08        # loudness of normal talking (RMS, about -22 dBFS); louder gets turned down
        self.floor = 0.3          # at most about -10 dB
        self.env = self.target
        self.factor = 1.0

    def feed(self, x) -> float:
        import numpy as np
        x = np.asarray(x, dtype=np.float32)
        if not len(x):
            return self.factor
        dt = len(x) / self.channels / self.rate
        rms = float(np.sqrt(np.mean(x * x)) + 1e-6)
        # envelope: rises fast (a bang), falls slowly (pauses between words don't pump the volume)
        k = 1 - math.exp(-dt / (0.03 if rms > self.env else 1.2))
        self.env += (rms - self.env) * k
        want = min(1.0, max(self.floor, self.target / max(self.env, 1e-4)))
        # turn down quickly, come back up slowly
        tau = 0.05 if want < self.factor else 0.8
        self.factor += (want - self.factor) * (1 - math.exp(-dt / tau))
        return self.factor


class Loudness:
    """The volume factor for each moment of a file's sound track, worked out from `start` (seconds) to the end."""
    RATE, STEP = 16000, 0.04       # Hz, seconds per value

    def __init__(self, path: str, track: int, start: float, ffmpeg: str):
        self.start = max(0.0, start)
        self.factors: list[float] = []
        self.done = False
        self._stop = False
        self._proc = None
        self._cmd = [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{self.start:.2f}", "-i", str(path), "-map",
                     f"0:a:{track}", "-vn", "-ac", "2", "-ar", str(self.RATE), "-f", "f32le", "-"]
        threading.Thread(target=self._read, name="loudness", daemon=True).start()

    def _read(self):
        lev = Leveler(self.RATE, 2)
        size = int(self.RATE * self.STEP) * 2 * 4
        try:
            import numpy as np
            self._proc = subprocess.Popen(self._cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          creationflags=NO_WINDOW | BELOW_NORMAL)
            while not self._stop:
                raw = self._proc.stdout.read(size)
                if len(raw) < size:
                    break
                self.factors.append(lev.feed(np.frombuffer(raw, dtype="<f4")))
        except OSError:
            pass
        finally:
            self.done = True
            if self._proc is not None:
                if self._proc.poll() is None and self._stop:
                    self._proc.kill()
                self._proc.stdout.close()
                self._proc.wait()

    def close(self):
        self._stop = True
        if self._proc is not None and self._proc.poll() is None:
            self._proc.kill()

    def at(self, sec: float) -> float | None:
        """The factor at `sec`; None = not worked out (yet)."""
        k = int((sec - self.start) / self.STEP)
        return self.factors[k] if 0 <= k < len(self.factors) else None


class Booster:
    """For a QMediaPlayer + its QAudioOutput. set(volume, normalize, muted) applies both."""

    def __init__(self, player, audio_output, path, parent=None):
        from PySide6.QtCore import QTimer
        self.player, self.out, self.path = player, audio_output, path
        self.timer = QTimer(parent)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._tick)
        self.loud: Loudness | None = None
        self.track = -1
        self.volume = 1.0
        self.factor = 1.0
        self.active = False

    @property
    def blocks(self) -> int:
        """Moments measured so far (tests)."""
        return len(self.loud.factors) if self.loud else 0

    def set(self, volume: float, normalize: bool, muted: bool = False):
        self.volume = max(0.0, min(1.0, volume))
        if normalize and not self.active:
            self.factor = 1.0
            self.active = True
            self.timer.start()
        elif not normalize and self.active:
            self.off()
        self.out.setMuted(muted)
        self.out.setVolume(self.volume * (self.factor if self.active else 1.0))

    def off(self):
        self.timer.stop()
        self.active = False
        if self.loud is not None:
            self.loud.close()
            self.loud = None
        self.out.setVolume(self.volume)

    def _tick(self):
        pos = self.player.position() / 1000 + 0.08       # a moment ahead: down before the bang is heard
        track = max(0, self.player.activeAudioTrack())
        if self.loud is None or track != self.track or pos < self.loud.start - 0.1:
            if not self.player.duration():
                return                                   # still opening
            import downloader
            ffmpeg = downloader.find_tool("ffmpeg")
            if not ffmpeg:
                return
            if self.loud is not None:
                self.loud.close()
            self.track = track
            self.loud = Loudness(self.path, track, pos - 10, ffmpeg)
        f = self.loud.at(pos)
        if f is not None and abs(f - self.factor) > 0.004:
            self.factor = f
            self.out.setVolume(self.volume * f)
