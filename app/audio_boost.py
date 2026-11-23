"""Louder than 100% and 'even out the volume' (dialogue normaliser / night mode) for the built-in player.

Qt's audio output cannot go above 100%. When boost or normalise is on, the player's normal output is muted
(it still keeps the clock) and the decoded audio, which Qt hands over in real time (QAudioBufferOutput),
is processed here and played through our own QAudioSink:
- gain up to 300%,
- normaliser: a slow automatic gain that lifts quiet talking and tames loud music/explosions, plus a
  soft limiter so nothing clips.
`Processor` has no Qt (tested on its own); `Booster` is the Qt plumbing.
"""

import math


class Processor:
    """Float32 interleaved stereo blocks in, same out. Keeps its state between blocks."""

    def __init__(self, rate: int = 48000, channels: int = 2):
        self.rate, self.channels = rate, channels
        self.gain = 1.0           # 1.0 = 100 %
        self.normalize = False
        self.target = 0.12        # RMS the normaliser aims for (about -18 dBFS)
        self.max_lift = 6.0       # at most +15.5 dB on quiet parts
        self.env = self.target
        self.agc = 1.0

    def process(self, x):
        import numpy as np
        x = np.asarray(x, dtype=np.float32)
        if not len(x):
            return x
        g = self.gain
        if self.normalize:
            frames = len(x) / self.channels
            rms = float(np.sqrt(np.mean(x * x)) + 1e-6)
            # envelope: rises fast (loud bang), falls slowly (pause between words)
            dt = frames / self.rate
            k = 1 - math.exp(-dt / (0.05 if rms > self.env else 1.5))
            self.env += (rms - self.env) * k
            want = min(self.max_lift, max(0.25, self.target / max(self.env, 1e-4)))
            if self.env < 0.004:     # near silence: don't pump the noise floor up
                want = min(want, 1.0)
            self.agc += (want - self.agc) * (1 - math.exp(-dt / 0.4))
            g *= self.agc
        y = x * g
        # soft limiter: linear up to 0.8, then smoothly towards 1.0 (never clips)
        over = np.abs(y) > 0.8
        if over.any():
            y[over] = np.sign(y[over]) * (0.8 + 0.2 * np.tanh((np.abs(y[over]) - 0.8) / 0.2))
        return y


class Booster:
    """Attach to a QMediaPlayer + its QAudioOutput. on() / off() switch the processed path."""

    def __init__(self, player, audio_output, parent=None):
        from PySide6.QtMultimedia import QAudioBufferOutput, QAudioFormat
        self.player, self.out = player, audio_output
        self.fmt = QAudioFormat()
        self.fmt.setSampleRate(48000)
        self.fmt.setChannelCount(2)
        self.fmt.setSampleFormat(QAudioFormat.Float)
        self.proc = Processor(48000, 2)
        self.buffers = QAudioBufferOutput(self.fmt, parent)
        self.buffers.audioBufferReceived.connect(self._buffer)
        self.sink = None
        self.dev = None
        self.active = False
        self.muted = False
        self.blocks = 0           # processed blocks (tests)

    def set(self, gain: float, normalize: bool, muted: bool = False):
        self.proc.gain, self.proc.normalize, self.muted = gain, normalize, muted
        need = gain > 1.0001 or normalize
        if need and not self.active:
            self.on()
        elif not need and self.active:
            self.off()
        if self.active and self.sink is not None:
            self.sink.setVolume(0.0 if muted else 1.0)

    def on(self):
        from PySide6.QtMultimedia import QAudioSink, QMediaDevices
        dev = self.out.device() if not self.out.device().isNull() else QMediaDevices.defaultAudioOutput()
        self.sink = QAudioSink(dev, self.fmt)
        self.sink.setBufferSize(48000 * 2 * 4 // 8)   # ~125 ms: small, keeps lips and voice together
        self.dev = self.sink.start()
        self.out.setVolume(1.0)
        self.out.setMuted(True)                       # Qt's own output keeps the clock, silently
        self.player.setAudioBufferOutput(self.buffers)
        self.active = True

    def off(self):
        self.player.setAudioBufferOutput(None)
        if self.sink is not None:
            self.sink.stop()
        self.sink = self.dev = None
        self.out.setMuted(self.muted)
        self.active = False

    def _buffer(self, buf):
        if not self.active or self.dev is None:
            return
        import numpy as np
        try:
            data = np.frombuffer(bytes(buf.constData()), dtype=np.float32)
        except (TypeError, ValueError):
            return
        y = self.proc.process(data)
        self.blocks += 1
        self.dev.write(y.tobytes())
