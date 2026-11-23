"""'Even out the volume' (night mode) for the built-in player.

The sound itself always plays through Qt's normal output, untouched (an earlier version re-played processed
audio from Python, which stuttered, and a boost above 100% distorted). Here we only LISTEN: Qt hands the decoded
audio over as it plays (QAudioBufferOutput), we measure how loud it is, and turn Qt's own volume down during
loud parts (music, explosions, shouting). Quiet talking stays at the volume the user chose, so the user can set
the volume higher and loud scenes no longer jump out.
`Leveler` has no Qt (tested on its own); `Booster` is the Qt plumbing (name kept for the player).
"""

import math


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


class Booster:
    """Attach to a QMediaPlayer + its QAudioOutput. set(volume, normalize, muted) applies both."""

    def __init__(self, player, audio_output, parent=None):
        from PySide6.QtMultimedia import QAudioBufferOutput, QAudioFormat
        self.player, self.out = player, audio_output
        fmt = QAudioFormat()
        fmt.setSampleRate(48000)
        fmt.setChannelCount(2)
        fmt.setSampleFormat(QAudioFormat.Float)
        self.lev = Leveler(48000, 2)
        self.buffers = QAudioBufferOutput(fmt, parent)
        self.buffers.audioBufferReceived.connect(self._buffer)
        self.volume = 1.0
        self.active = False
        self.blocks = 0           # measured blocks (tests)

    def set(self, volume: float, normalize: bool, muted: bool = False):
        self.volume = max(0.0, min(1.0, volume))
        if normalize and not self.active:
            self.lev.factor = 1.0
            self.player.setAudioBufferOutput(self.buffers)
            self.active = True
        elif not normalize and self.active:
            self.off()
        self.out.setMuted(muted)
        self.out.setVolume(self.volume * (self.lev.factor if self.active else 1.0))

    def off(self):
        self.player.setAudioBufferOutput(None)
        self.active = False
        self.out.setVolume(self.volume)

    def _buffer(self, buf):
        if not self.active:
            return
        import numpy as np
        try:
            data = np.frombuffer(bytes(buf.constData()), dtype=np.float32)
        except (TypeError, ValueError):
            return
        f = self.lev.feed(data)
        self.blocks += 1
        self.out.setVolume(self.volume * f)
