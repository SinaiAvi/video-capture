"""GPU picture modes of the built-in player: Sharpen (720p and lower) and Anime4K (anime4k.py, up to 1080p).

Qt Multimedia has no hook for video filters, so this draws the frames itself on the GPU:
  * the player's QGraphicsView gets an OpenGL viewport (QOpenGLWidget) while a mode is on
  * every decoded frame (QVideoSink.videoFrameChanged): its NV12 / YUV420P planes are uploaded as they are and
    turned into RGB by a shader (BT.709 / BT.601, limited range) - ~7 ms for 1080p instead of ~17 ms for Qt's
    own CPU conversion (QVideoFrame.toImage, still used for other frame formats)
  * Sharpen: a fragment shader scales it to the window (bilinear) and sharpens it with a contrast-adaptive
    sharpening pass (like AMD's CAS / the sharpening half of FSR 1: strong on soft edges, gentle where contrast
    is already high, so no halos on line art)
  * Anime4K: SharpenItem(anime="balanced") runs the Anime4K passes on the RGB frame instead
Everything else (subtitles, overlays) is still painted by Qt on top. shown / received counts the decoded frames
that made it to the screen; the player lowers the level or switches the mode off when frames are dropped.
Anime4K's GPU time is measured every 12th frame (glFinish) -> gpu_ms().
"""

import struct
import time

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QOpenGLContext
from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLPixelTransferOptions, QOpenGLShader,
                              QOpenGLShaderProgram, QOpenGLTexture)
from PySide6.QtWidgets import QGraphicsObject

BUDGET_MS = 14.0           # average CPU time per frame (copy + upload) above which Sharpen is not smooth
MAX_SOURCE_HEIGHT = 1000   # 1080p and up are sharp already - Sharpen is offered for smaller videos
ANIME4K_MAX_HEIGHT = 1100  # Anime4K: up to 1080p (it still helps 1080p on a bigger screen)
RENDERER = ""            # GL_RENDERER of the player's OpenGL picture (set on first paint)
MIN_SHOWN = 0.9            # fewer decoded frames than this reach the screen = too slow (judged over ~3 s)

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
# YUV planes -> RGB, drawn into a texture (first row of the frame = first row of the texture)
YUV = """
uniform sampler2D ty;
uniform sampler2D tu;
uniform sampler2D tv;
uniform highp float nv12;
uniform highp float bt709;
uniform highp float full;
varying highp vec2 uv;
void main() {
    vec2 p = vec2(uv.x, 1.0 - uv.y);
    float y = texture2D(ty, p).r;
    vec2 c = nv12 > 0.5 ? texture2D(tu, p).rg : vec2(texture2D(tu, p).r, texture2D(tv, p).r);
    if (full < 0.5) { y = (y - 16.0 / 255.0) * (255.0 / 219.0); c = (c - 16.0 / 255.0) * (255.0 / 224.0); }
    c -= 0.5;
    vec3 rgb = bt709 > 0.5
        ? vec3(y + 1.5748 * c.y, y - 0.1873 * c.x - 0.4681 * c.y, y + 1.8556 * c.x)
        : vec3(y + 1.402 * c.y, y - 0.344136 * c.x - 0.714136 * c.y, y + 1.772 * c.x);
    gl_FragColor = vec4(clamp(rgb, 0.0, 1.0), 1.0);
}
"""
GL_FLOAT, GL_TRIANGLE_STRIP, GL_FRAMEBUFFER = 0x1406, 0x0005, 0x8D40
GL_TEXTURE_2D, GL_TEXTURE0 = 0x0DE1, 0x84C0
GL_LINEAR, GL_CLAMP_TO_EDGE = 0x2601, 0x812F
GL_MIN_FILTER, GL_MAG_FILTER, GL_WRAP_S, GL_WRAP_T = 0x2801, 0x2800, 0x2802, 0x2803



def fit_scale(w: float, h: float, iw: float, ih: float) -> float:
    """How much the video is scaled to fit a w x h area. When the area is just a few pixels short of a whole number
    times the video (full screen keeps a 1-px window border: 3838x2158 for 1920x1080 on a 4K screen), it is that
    whole number (x2: 3840x2160, every pixel exact) and the outermost pixel row is cut, not the whole picture
    shrunk and softened."""
    if not (w and h and iw and ih):
        return 1.0
    fit = min(w / iw, h / ih)
    n = round(fit)
    if n >= 1 and 0 <= n - fit < n * 0.004:
        return float(n)
    return max(w / iw, h / ih) if max(w / iw, h / ih) - fit < fit * 0.004 else fit

class SharpenItem(QGraphicsObject):
    """Draws the current video frame, scaled to fit (letterboxed) and sharpened (or Anime4K), with OpenGL."""

    def __init__(self, strength: float = 0.6, anime: str = ""):
        super().__init__()
        self.anime = anime                # "" = sharpen shader, else an Anime4K level (anime4k.MODES)
        self.pipe = None
        self.gpu: list[float] = []        # Anime4K: ms per frame incl. GPU (every 12th frame), last 8
        self.size = (0.0, 0.0)
        self.strength = strength
        self.vframe: QVideoFrame | None = None
        self.fw = self.fh = 0             # frame size
        self._new = False
        self.prog = self.yuv = self.vbo = self.tex = self.rgb = None
        self.planes: dict[str, QOpenGLTexture] = {}
        self.src = 0                      # texture id of the current frame in RGB
        self.costs: list[float] = []      # ms per frame (copy + upload), last 48
        self.failed = ""
        self.frames = 0                   # paints
        self.received = 0                 # decoded frames handed over
        self.shown = 0                    # ... of which were drawn
        self.path = ""                    # how frames are uploaded: "yuv" or "image"
        self.want_grab = False            # tests / screenshots: copy the next drawn picture into .grabbed
        self.grabbed: QImage | None = None  # (screen capture can't see OpenGL windows on Windows)

    def boundingRect(self) -> QRectF:
        return QRectF(0, 0, *self.size)

    def set_size(self, w: float, h: float):
        self.prepareGeometryChange()
        self.size = (w, h)

    def frame(self, vf):
        """QVideoSink.videoFrameChanged -> keep the frame for the next paint (uploaded there, GL current)."""
        if not vf.isValid():
            return
        self.vframe = QVideoFrame(vf)
        self.fw, self.fh = vf.width(), vf.height()
        self._new = True
        self.received += 1
        self.update()

    def _add_cost(self, t0: float):
        self.costs.append((time.perf_counter() - t0) * 1000)
        del self.costs[:-48]

    def average_ms(self) -> float:
        return sum(self.costs) / len(self.costs) if self.costs else 0.0

    def gpu_ms(self) -> float:
        return sum(self.gpu) / len(self.gpu) if self.gpu else 0.0

    # ------------------------------------------------------------------ GL
    def _setup(self) -> bool:
        prog, yuv = QOpenGLShaderProgram(), QOpenGLShaderProgram()
        for pr, frag in ((prog, FRAGMENT), (yuv, YUV)):
            if not (pr.addShaderFromSourceCode(QOpenGLShader.Vertex, VERTEX)
                    and pr.addShaderFromSourceCode(QOpenGLShader.Fragment, frag) and pr.link()):
                self.failed = pr.log() or "shader error"
                return False
        vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        vbo.create()
        vbo.bind()
        data = struct.pack("8f", -1, -1, 1, -1, -1, 1, 1, 1)
        vbo.allocate(data, len(data))
        vbo.release()
        self.prog, self.yuv, self.vbo = prog, yuv, vbo
        return True

    def _quad(self, f, pr):
        self.vbo.bind()
        loc = pr.attributeLocation("pos")
        pr.enableAttributeArray(loc)
        pr.setAttributeBuffer(loc, GL_FLOAT, 0, 2, 0)
        f.glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)
        pr.disableAttributeArray(loc)
        self.vbo.release()

    @staticmethod
    def _texture(w: int, h: int, fmt) -> QOpenGLTexture:
        t = QOpenGLTexture(QOpenGLTexture.Target2D)
        t.setSize(w, h)
        t.setFormat(fmt)
        t.allocateStorage()
        t.setMinMagFilters(QOpenGLTexture.Linear, QOpenGLTexture.Linear)
        t.setWrapMode(QOpenGLTexture.ClampToEdge)
        return t

    def _plane(self, name: str, w: int, h: int, fmt, src_fmt, data, row: int):
        t = self.planes.get(name)
        if t is None or t.width() != w or t.height() != h:
            t = self.planes[name] = self._texture(w, h, fmt)
        o = QOpenGLPixelTransferOptions()
        o.setRowLength(row)
        o.setAlignment(1)
        t.setData(src_fmt, QOpenGLTexture.UInt8, data, o)

    def _upload(self, f, fb: int):
        """The new frame -> self.src (an RGB texture): YUV planes + shader when possible, else via QImage."""
        fr, w, h = self.vframe, self.fw, self.fh
        t0 = time.perf_counter()
        self._new = False
        pf = fr.pixelFormat()
        nv12 = pf == QVideoFrameFormat.Format_NV12
        if (nv12 or pf == QVideoFrameFormat.Format_YUV420P) and w % 2 == 0 and h % 2 == 0 \
                and fr.map(QVideoFrame.MapMode.ReadOnly):
            try:
                self._plane("y", w, h, QOpenGLTexture.R8_UNorm, QOpenGLTexture.Red, fr.bits(0), fr.bytesPerLine(0))
                if nv12:
                    self._plane("u", w // 2, h // 2, QOpenGLTexture.RG8_UNorm, QOpenGLTexture.RG, fr.bits(1),
                                fr.bytesPerLine(1) // 2)
                else:
                    self._plane("u", w // 2, h // 2, QOpenGLTexture.R8_UNorm, QOpenGLTexture.Red, fr.bits(1),
                                fr.bytesPerLine(1))
                    self._plane("v", w // 2, h // 2, QOpenGLTexture.R8_UNorm, QOpenGLTexture.Red, fr.bits(2),
                                fr.bytesPerLine(2))
            finally:
                fr.unmap()
            if self.rgb is None or self.rgb.width() != w or self.rgb.height() != h:
                self.rgb = QOpenGLFramebufferObject(w, h)
                f.glBindTexture(GL_TEXTURE_2D, self.rgb.texture())
                for k, v in ((GL_MIN_FILTER, GL_LINEAR), (GL_MAG_FILTER, GL_LINEAR),
                             (GL_WRAP_S, GL_CLAMP_TO_EDGE), (GL_WRAP_T, GL_CLAMP_TO_EDGE)):
                    f.glTexParameteri(GL_TEXTURE_2D, k, v)
                f.glBindTexture(GL_TEXTURE_2D, 0)
            sf = fr.surfaceFormat()
            cs = sf.colorSpace()
            bt709 = cs == QVideoFrameFormat.ColorSpace_BT709 or (cs == QVideoFrameFormat.ColorSpace_Undefined
                                                                and h >= 600)
            full = sf.colorRange() == QVideoFrameFormat.ColorRange_Full
            self.rgb.bind()
            f.glViewport(0, 0, w, h)
            pr = self.yuv
            pr.bind()
            for unit, name in enumerate(("y", "u", "v")):
                if name in self.planes:
                    self.planes[name].bind(unit)
                pr.setUniformValue1i(pr.uniformLocation("t" + name), unit)
            pr.setUniformValue1f(pr.uniformLocation("nv12"), 1.0 if nv12 else 0.0)
            pr.setUniformValue1f(pr.uniformLocation("bt709"), 1.0 if bt709 else 0.0)
            pr.setUniformValue1f(pr.uniformLocation("full"), 1.0 if full else 0.0)
            self._quad(f, pr)
            pr.release()
            f.glActiveTexture(GL_TEXTURE0)
            f.glBindFramebuffer(GL_FRAMEBUFFER, fb)
            self.src, self.path = self.rgb.texture(), "yuv"
        else:
            img = fr.toImage()
            if img.isNull():
                return
            if img.format() != QImage.Format_RGBA8888:
                img = img.convertToFormat(QImage.Format_RGBA8888)
            if self.tex is None or self.tex.width() != img.width() or self.tex.height() != img.height():
                self.tex = self._texture(img.width(), img.height(), QOpenGLTexture.RGBA8_UNorm)
            self.tex.setData(QOpenGLTexture.RGBA, QOpenGLTexture.UInt8, img.constBits())
            self.src, self.path = self.tex.textureId(), "image"
            self.fw, self.fh = img.width(), img.height()
        self.shown += 1
        self._add_cost(t0)

    def paint(self, painter, option, widget=None):
        w, h = self.size
        painter.fillRect(QRectF(0, 0, w, h), QColor(0, 0, 0))
        if self.vframe is None or self.failed or not w or not h or not self.fw or not self.fh:
            return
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
            if self.prog is None:
                global RENDERER
                try:
                    RENDERER = (f.glGetString(0x1F01) or "")   # GL_RENDERER: which graphics chip draws it
                except Exception:  # noqa: BLE001
                    pass
                if not self._setup():
                    return
            fb = dev.defaultFramebufferObject() if hasattr(dev, "defaultFramebufferObject") else \
                ctx.defaultFramebufferObject()
            if self._new or not self.src:
                self._upload(f, fb)
            if not self.src:
                return
            iw, ih = self.fw, self.fh
            scale = fit_scale(w, h, iw, ih)
            tw, th = iw * scale, ih * scale
            x, y = (w - tw) / 2, (h - th) / 2
            # viewport in device pixels, GL's origin is bottom-left
            vx, vy, vw, vh = int(x * dpr), int((full_h - y - th) * dpr), int(tw * dpr), int(th * dpr)
            if self.anime:
                draw = self._paint_anime4k(f, fb, iw, ih, vx, vy, vw, vh)
            else:
                def draw(x0, y0):
                    f.glViewport(x0, y0, vw, vh)
                    pr = self.prog
                    pr.bind()
                    f.glActiveTexture(GL_TEXTURE0)
                    f.glBindTexture(GL_TEXTURE_2D, self.src)
                    pr.setUniformValue1i(pr.uniformLocation("tex"), 0)
                    pr.setUniformValue(pr.uniformLocation("texel"), 1.0 / iw, 1.0 / ih)
                    pr.setUniformValue1f(pr.uniformLocation("sharp"), float(self.strength))
                    self._quad(f, pr)
                    f.glBindTexture(GL_TEXTURE_2D, 0)
                    pr.release()
                draw(vx, vy)
            if self.want_grab and draw is not None:
                self.want_grab = False
                out = QOpenGLFramebufferObject(vw, vh)
                out.bind()
                draw(0, 0)
                self.grabbed = out.toImage()
                f.glBindFramebuffer(GL_FRAMEBUFFER, fb)
            f.glViewport(0, 0, int(dev.width() * dpr), int(full_h * dpr))
            self.frames += 1
        except Exception as e:   # noqa: BLE001 - never break the player; it falls back to the plain picture
            self.failed = str(e) or type(e).__name__
        finally:
            painter.endNativePainting()

    def _paint_anime4k(self, f, fb, iw, ih, vx, vy, vw, vh):
        import anime4k
        if self.pipe is None:
            self.pipe = anime4k.Pipeline(f, self.anime)
            if self.pipe.error:
                self.failed = self.pipe.error
                return None
        measure = self.frames % 12 == 0
        t0 = time.perf_counter()
        tid, _, _ = self.pipe.run(self.src, iw, ih, vw, vh)
        f.glBindFramebuffer(GL_FRAMEBUFFER, fb)
        self.pipe.draw(tid, vx, vy, vw, vh)
        if measure:
            f.glFinish()
            self.gpu.append((time.perf_counter() - t0) * 1000)
            del self.gpu[:-8]
        return lambda x0, y0: self.pipe.draw(tid, x0, y0, vw, vh)

    def release_gl(self):
        """Free the GPU objects - call while the GL viewport's context is current (the player does, also when it
        closes: freed later by garbage collection with no context current, Qt crashed)."""
        if self.pipe is not None:
            self.pipe.release()
        if self.vbo is not None and hasattr(self.vbo, "destroy"):
            try:
                self.vbo.destroy()
            except RuntimeError:
                pass
        self.prog = self.yuv = self.vbo = self.tex = self.rgb = self.pipe = None
        self.planes = {}
        self.src = 0
