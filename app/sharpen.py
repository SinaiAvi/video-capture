"""Sharper picture for low-resolution video (720p and below) in the built-in player.

Qt Multimedia has no hook for video filters, so this draws the frames itself on the GPU:
  * the player's QGraphicsView gets an OpenGL viewport (QOpenGLWidget) while the mode is on
  * every decoded frame (QVideoSink.videoFrameChanged) -> QImage -> one texture upload (720p ≈ 3.7 MB)
  * a fragment shader scales it to the window (bilinear) and sharpens it with a contrast-adaptive sharpening
    pass (like AMD's CAS / the sharpening half of FSR 1: strong on soft edges, gentle where contrast is
    already high, so no halos on line art)
Everything else (subtitles, overlays) is still painted by Qt on top. If the frame copy costs too much on this
PC (average > BUDGET_MS), the player switches the mode off again and says so.
"""

import struct
import time

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QOpenGLContext
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture
from PySide6.QtWidgets import QGraphicsObject

BUDGET_MS = 14.0          # average CPU time per frame (copy + upload) above which the mode is not smooth
MAX_SOURCE_HEIGHT = 1000  # 1080p and up are sharp already - the mode is offered for smaller videos

VERTEX = """
attribute highp vec2 pos;
varying highp vec2 uv;
void main() {
    uv = vec2(pos.x * 0.5 + 0.5, 0.5 - pos.y * 0.5);
    gl_Position = vec4(pos, 0.0, 1.0);
}
"""
FRAGMENT = """
uniform sampler2D tex;
uniform highp vec2 texel;
uniform highp float sharp;
varying highp vec2 uv;
void main() {
    vec3 e = texture2D(tex, uv).rgb;
    vec3 b = texture2D(tex, uv + vec2(0.0, -texel.y)).rgb;
    vec3 d = texture2D(tex, uv + vec2(-texel.x, 0.0)).rgb;
    vec3 f = texture2D(tex, uv + vec2(texel.x, 0.0)).rgb;
    vec3 h = texture2D(tex, uv + vec2(0.0, texel.y)).rgb;
    vec3 mn = min(e, min(min(b, d), min(f, h)));
    vec3 mx = max(e, max(max(b, d), max(f, h)));
    vec3 amp = sqrt(clamp(min(mn, 1.0 - mx) / max(mx, vec3(0.0001)), 0.0, 1.0));
    vec3 w = -amp * mix(0.125, 0.2, sharp);
    vec3 c = (e + w * (b + d + f + h)) / (1.0 + 4.0 * w);
    gl_FragColor = vec4(clamp(c, 0.0, 1.0), 1.0);
}
"""
GL_FLOAT, GL_TRIANGLE_STRIP, GL_COLOR_BUFFER_BIT = 0x1406, 0x0005, 0x4000


class SharpenItem(QGraphicsObject):
    """Draws the current video frame, scaled to fit (letterboxed) and sharpened, with OpenGL."""

    def __init__(self, strength: float = 0.6):
        super().__init__()
        self.size = (0.0, 0.0)
        self.strength = strength
        self.image: QImage | None = None
        self._new = False
        self.prog = self.vbo = self.tex = None
        self.costs: list[float] = []      # ms per frame (copy + upload), last 48
        self.failed = ""
        self.frames = 0

    def boundingRect(self) -> QRectF:
        return QRectF(0, 0, *self.size)

    def set_size(self, w: float, h: float):
        self.prepareGeometryChange()
        self.size = (w, h)

    def frame(self, vf):
        """QVideoSink.videoFrameChanged -> keep the picture for the next paint."""
        t0 = time.perf_counter()
        img = vf.toImage()
        if img.isNull():
            return
        if img.format() != QImage.Format_RGBA8888:
            img = img.convertToFormat(QImage.Format_RGBA8888)
        self.image, self._new = img, True
        self._add_cost(t0)
        self.update()

    def _add_cost(self, t0: float):
        self.costs.append((time.perf_counter() - t0) * 1000)
        del self.costs[:-48]

    def average_ms(self) -> float:
        return sum(self.costs) / len(self.costs) if self.costs else 0.0

    # ------------------------------------------------------------------ GL
    def _setup(self):
        prog = QOpenGLShaderProgram()
        if not (prog.addShaderFromSourceCode(QOpenGLShader.Vertex, VERTEX)
                and prog.addShaderFromSourceCode(QOpenGLShader.Fragment, FRAGMENT) and prog.link()):
            self.failed = prog.log() or "shader error"
            return False
        vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        vbo.create()
        vbo.bind()
        data = struct.pack("8f", -1, -1, 1, -1, -1, 1, 1, 1)
        vbo.allocate(data, len(data))
        vbo.release()
        self.prog, self.vbo = prog, vbo
        return True

    def _upload(self):
        img = self.image
        t0 = time.perf_counter()
        tex = self.tex
        if tex is None or tex.width() != img.width() or tex.height() != img.height():
            if tex is not None:
                tex.destroy()
            tex = QOpenGLTexture(QOpenGLTexture.Target2D)
            tex.setSize(img.width(), img.height())
            tex.setFormat(QOpenGLTexture.RGBA8_UNorm)
            tex.allocateStorage()
            tex.setMinMagFilters(QOpenGLTexture.Linear, QOpenGLTexture.Linear)
            tex.setWrapMode(QOpenGLTexture.ClampToEdge)
            self.tex = tex
        tex.setData(QOpenGLTexture.RGBA, QOpenGLTexture.UInt8, img.constBits())
        self._new = False
        if self.costs:
            self.costs[-1] += (time.perf_counter() - t0) * 1000

    def paint(self, painter, option, widget=None):
        w, h = self.size
        painter.fillRect(QRectF(0, 0, w, h), QColor(0, 0, 0))
        if self.image is None or self.failed or not w or not h:
            return
        iw, ih = self.image.width(), self.image.height()
        scale = min(w / iw, h / ih)
        tw, th = iw * scale, ih * scale
        x, y = (w - tw) / 2, (h - th) / 2
        dev = painter.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        full_h = (dev.height() if dev is not None else h)
        painter.beginNativePainting()
        try:
            ctx = QOpenGLContext.currentContext()
            if ctx is None:
                self.failed = "no OpenGL"
                return
            f = ctx.functions()
            if self.prog is None and not self._setup():
                return
            if self._new or self.tex is None:
                self._upload()
            # viewport in device pixels, GL's origin is bottom-left
            f.glViewport(int(x * dpr), int((full_h - y - th) * dpr), int(tw * dpr), int(th * dpr))
            self.prog.bind()
            self.tex.bind(0)
            pr = self.prog
            pr.setUniformValue1i(pr.uniformLocation("tex"), 0)
            pr.setUniformValue(pr.uniformLocation("texel"), 1.0 / iw, 1.0 / ih)
            pr.setUniformValue1f(pr.uniformLocation("sharp"), float(self.strength))
            self.vbo.bind()
            loc = self.prog.attributeLocation("pos")
            self.prog.enableAttributeArray(loc)
            self.prog.setAttributeBuffer(loc, GL_FLOAT, 0, 2, 0)
            f.glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)
            self.prog.disableAttributeArray(loc)
            self.vbo.release()
            self.tex.release()
            self.prog.release()
            f.glViewport(0, 0, int(dev.width() * dpr), int(full_h * dpr))
            self.frames += 1
        except Exception as e:   # noqa: BLE001 - never break the player; it falls back to the plain picture
            self.failed = str(e) or type(e).__name__
        finally:
            painter.endNativePainting()

    def release_gl(self):
        """Free the GPU objects (call while the GL viewport's context is current, or just drop them)."""
        self.prog = self.vbo = self.tex = None
