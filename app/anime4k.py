"""Anime4K upscaling, live in the built-in player (OpenGL).

Anime4K (github.com/bloc97/Anime4K, MIT) is a set of small neural networks written as mpv "user shaders":
GLSL passes with //! headers (HOOK, BIND, SAVE, WIDTH/HEIGHT/WHEN in reverse-Polish notation, COMPONENTS).
Qt has no mpv, so this module reads those files and runs the passes itself with framebuffer objects:

  frame (RGBA texture, the video's own size)
    -> MAIN passes (Restore CNN: cleans blur/compression; Upscale CNN x2: draws the lines at twice the size;
       auto-downscale / second x2 depending on how big the picture is on screen)
    -> PREKERNEL passes (clamp highlights = no ringing)
    -> drawn scaled to the video's rectangle on screen.

The shader files are in app/shaders/anime4k (copied unchanged from the Anime4K v4.0 release).
Modes ("Mode A" = for blurry/low-res anime, the usual choice):
    fast     Restore S  + Upscale S  (+ Upscale S)
    balanced Restore M  + Upscale M  (+ Upscale S)
    high     Restore VL + Upscale VL (+ Upscale M)
"""

from __future__ import annotations

import re
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat,
                              QOpenGLShader, QOpenGLShaderProgram)



def _shader_dir() -> Path:
    try:
        from paths import PROGRAM_DIR, SOURCE_DIR
        dirs = (PROGRAM_DIR / "shaders" / "anime4k", SOURCE_DIR / "shaders" / "anime4k")
    except ImportError:
        dirs = ()
    for d in (*dirs, Path(__file__).parent / "shaders" / "anime4k"):
        if d.is_dir():
            return d
    return Path(__file__).parent / "shaders" / "anime4k"


SHADER_DIR = _shader_dir()
MODES = {
    "fast": ["Clamp_Highlights", "Restore_CNN_S", "Upscale_CNN_x2_S", "AutoDownscalePre_x2",
             "AutoDownscalePre_x4", "Upscale_CNN_x2_S"],
    "balanced": ["Clamp_Highlights", "Restore_CNN_M", "Upscale_CNN_x2_M", "AutoDownscalePre_x2",
                 "AutoDownscalePre_x4", "Upscale_CNN_x2_S"],
    "high": ["Clamp_Highlights", "Restore_CNN_VL", "Upscale_CNN_x2_VL", "AutoDownscalePre_x2",
             "AutoDownscalePre_x4", "Upscale_CNN_x2_M"],
}
MODE_NAMES = {"fast": "Fast", "balanced": "Balanced", "high": "High quality"}

GL_TEXTURE_2D, GL_TEXTURE0, GL_FRAMEBUFFER = 0x0DE1, 0x84C0, 0x8D40
GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER, GL_LINEAR = 0x2801, 0x2800, 0x2601
GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE = 0x2802, 0x2803, 0x812F
GL_RGBA16F, GL_FLOAT, GL_TRIANGLE_STRIP = 0x881A, 0x1406, 0x0005


@dataclass
class Pass:
    desc: str = ""
    hook: str = "MAIN"
    binds: list[str] = field(default_factory=list)
    save: str = ""
    width: str = ""
    height: str = ""
    when: str = ""
    body: str = ""


def parse(text: str) -> list[Pass]:
    """mpv user-shader file -> passes (only the header keys Anime4K uses)."""
    passes: list[Pass] = []
    cur: Pass | None = None
    body: list[str] = []
    in_header = False
    for line in text.splitlines():
        if line.startswith("//!"):
            if not in_header:            # a new pass starts
                if cur is not None:
                    cur.body = "\n".join(body)
                cur, body, in_header = Pass(), [], True
                passes.append(cur)
            key, _, val = line[3:].partition(" ")
            val = val.strip()
            if key == "DESC":
                cur.desc = val
            elif key == "HOOK":
                cur.hook = val
            elif key == "BIND":
                cur.binds.append(val)
            elif key == "SAVE":
                cur.save = val
            elif key == "WIDTH":
                cur.width = val
            elif key == "HEIGHT":
                cur.height = val
            elif key == "WHEN":
                cur.when = val
            continue
        in_header = False
        if cur is not None:
            body.append(line)
    if cur is not None:
        cur.body = "\n".join(body)
    return passes


def rpn(expr: str, sizes: dict[str, tuple[float, float]]) -> float:
    """mpv's reverse-Polish size expressions: 'OUTPUT.w MAIN.w / 1.2 >'."""
    st: list[float] = []
    for tok in expr.split():
        if tok in ("+", "-", "*", "/", ">", "<", "="):
            b, a = st.pop(), st.pop()
            st.append({"+": a + b, "-": a - b, "*": a * b, "/": a / b if b else 0.0,
                       ">": float(a > b), "<": float(a < b), "=": float(a == b)}[tok])
        elif tok == "!":
            st.append(float(not st.pop()))
        elif re.fullmatch(r"[-+]?[0-9.]+", tok):
            st.append(float(tok))
        else:
            name, _, comp = tok.rpartition(".")
            w, h = sizes[name]
            st.append(w if comp == "w" else h)
    return st[-1] if st else 0.0


def mode_source(mode: str) -> str:
    """All shader files of a mode in one text (what mpv / ffmpeg's libplacebo take as one file)."""
    return "\n".join((SHADER_DIR / f"Anime4K_{name}.glsl").read_text(encoding="utf-8") for name in MODES[mode])


def load_mode(mode: str) -> list[Pass]:
    return parse(mode_source(mode))


VERTEX = """#version 330
in vec2 vpos;
out vec2 v_pos;
void main() {
    v_pos = vpos * 0.5 + 0.5;
    gl_Position = vec4(vpos, 0.0, 1.0);
}
"""
# the final draw to the screen: top of the picture = first row of the texture
BLIT = """#version 330
in vec2 v_pos;
out vec4 color;
uniform sampler2D tex;
void main() { color = vec4(clamp(texture(tex, vec2(v_pos.x, 1.0 - v_pos.y)).rgb, 0.0, 1.0), 1.0); }
"""


def _fragment(p: Pass) -> str:
    names = list(dict.fromkeys(p.binds))
    lines = ["#version 330", "in vec2 v_pos;", "out vec4 frag_out;"]
    for n in names:
        src = n
        lines += [f"uniform sampler2D {src}_raw;", f"uniform vec2 {src}_size;", f"uniform vec2 {src}_pt;",
                  f"#define {src}_pos v_pos", f"#define {src}_mul 1.0",
                  f"#define {src}_tex(p) texture({src}_raw, (p))",
                  f"#define {src}_texOff(off) {src}_tex(v_pos + {src}_pt * (off))"]
    if "HOOKED" in names and p.hook not in names:   # mpv: the hooked texture is also bound under its own name
        h = p.hook
        lines += [f"#define {h}_{s} HOOKED_{s}" for s in ("raw", "size", "pt", "pos", "mul", "tex", "texOff")]
    lines += ["#define texture2D texture", p.body, "void main() { frag_out = hook(); }"]
    return "\n".join(lines)


class Pipeline:
    """Runs one Anime4K mode on the current GL context. Make it while the context is current."""

    def __init__(self, functions, mode: str = "balanced"):
        self.f = functions
        self.mode = mode
        self.passes = load_mode(mode)
        self.progs: list[QOpenGLShaderProgram | None] = []
        self.locs: list[dict] = []
        self.error = ""
        for p in self.passes:
            prog = QOpenGLShaderProgram()
            prog.bindAttributeLocation("vpos", 0)
            if not (prog.addShaderFromSourceCode(QOpenGLShader.Vertex, VERTEX)
                    and prog.addShaderFromSourceCode(QOpenGLShader.Fragment, _fragment(p)) and prog.link()):
                self.error = f"{p.desc}: {prog.log()[:300]}"
                break
            self.progs.append(prog)
            names = list(dict.fromkeys(p.binds))
            self.locs.append({n: (prog.uniformLocation(f"{n}_raw"), prog.uniformLocation(f"{n}_size"),
                                  prog.uniformLocation(f"{n}_pt")) for n in names})
        self.blit = QOpenGLShaderProgram()
        self.blit.bindAttributeLocation("vpos", 0)
        if not self.error and not (self.blit.addShaderFromSourceCode(QOpenGLShader.Vertex, VERTEX)
                                   and self.blit.addShaderFromSourceCode(QOpenGLShader.Fragment, BLIT)
                                   and self.blit.link()):
            self.error = "blit: " + self.blit.log()[:300]
        self.vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        self.vbo.create()
        self.vbo.bind()
        data = struct.pack("8f", -1, -1, 1, -1, -1, 1, 1, 1)
        self.vbo.allocate(data, len(data))
        self.vbo.release()
        self.pool: dict[tuple[int, int], list[QOpenGLFramebufferObject]] = {}
        self.ran = 0           # passes run in the last frame

    def release(self):
        """Free every GPU object NOW - call while this pipeline's GL context is current. Left to Python's garbage
        collection they were freed later with no context current (a new player opening), and Qt crashed
        (access violation in Qt6Gui, 2026-12-02)."""
        try:
            if self.vbo is not None and self.vbo.isCreated():
                self.vbo.destroy()
        except RuntimeError:
            pass
        self.vbo = None
        self.pool = {}
        self.progs = []
        self.blit = None

    # ------------------------------------------------------------------ textures
    def _fbo(self, w: int, h: int) -> QOpenGLFramebufferObject:
        free = self.pool.setdefault((w, h), [])
        if free:
            return free.pop()
        fmt = QOpenGLFramebufferObjectFormat()
        fmt.setInternalTextureFormat(GL_RGBA16F)
        fbo = QOpenGLFramebufferObject(w, h, fmt)
        f = self.f
        f.glBindTexture(GL_TEXTURE_2D, fbo.texture())
        for k, v in ((GL_TEXTURE_MIN_FILTER, GL_LINEAR), (GL_TEXTURE_MAG_FILTER, GL_LINEAR),
                     (GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE), (GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)):
            f.glTexParameteri(GL_TEXTURE_2D, k, v)
        f.glBindTexture(GL_TEXTURE_2D, 0)
        return fbo

    def _quad(self, prog: QOpenGLShaderProgram):
        self.vbo.bind()
        prog.enableAttributeArray(0)
        prog.setAttributeBuffer(0, GL_FLOAT, 0, 2, 0)
        self.f.glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)
        prog.disableAttributeArray(0)
        self.vbo.release()

    # ------------------------------------------------------------------ one frame
    def run(self, src_tex: int, src_w: int, src_h: int, out_w: int, out_h: int):
        """Run all passes; returns (texture id, w, h) of the final picture (still to be scaled to out_w x out_h)."""
        f = self.f
        # name -> (texture id, w, h, fbo or None)
        tex: dict[str, tuple[int, int, int, object]] = {"MAIN": (src_tex, src_w, src_h, None),
                                                        "NATIVE": (src_tex, src_w, src_h, None)}
        owned: list[QOpenGLFramebufferObject] = []
        self.ran = 0
        for stage in ("MAIN", "PREKERNEL"):
            for p, prog, locs in zip(self.passes, self.progs, self.locs):
                if p.hook != stage:
                    continue
                hooked = "MAIN"
                sizes = {n: (v[1], v[2]) for n, v in tex.items()}
                sizes["HOOKED"] = sizes[hooked]
                sizes["OUTPUT"] = (out_w, out_h)
                if p.when and not rpn(p.when, sizes):
                    continue
                w = int(round(rpn(p.width, sizes))) if p.width else sizes[hooked][0]
                h = int(round(rpn(p.height, sizes))) if p.height else sizes[hooked][1]
                fbo = self._fbo(w, h)
                owned.append(fbo)
                fbo.bind()
                f.glViewport(0, 0, w, h)
                prog.bind()
                for unit, (name, (l_raw, l_size, l_pt)) in enumerate(locs.items()):
                    tid, tw, th, _ = tex[hooked if name == "HOOKED" else name]
                    f.glActiveTexture(GL_TEXTURE0 + unit)
                    f.glBindTexture(GL_TEXTURE_2D, tid)
                    prog.setUniformValue1i(l_raw, unit)
                    prog.setUniformValue(l_size, float(tw), float(th))
                    prog.setUniformValue(l_pt, 1.0 / tw, 1.0 / th)
                self._quad(prog)
                target = p.save or hooked
                old = tex.get(target)
                tex[target] = (fbo.texture(), w, h, fbo)
                if old and old[3] is not None and all(v[3] is not old[3] for v in tex.values()):
                    owned.remove(old[3])      # nothing names it any more: free for the next passes
                    self.pool[(old[1], old[2])].append(old[3])
                self.ran += 1
        f.glActiveTexture(GL_TEXTURE0)
        f.glBindTexture(GL_TEXTURE_2D, 0)
        for fbo in owned:            # back to the pool for the next frame (the result is used before that)
            self.pool[(fbo.width(), fbo.height())].append(fbo)
        tid, w, h, _ = tex["MAIN"]
        return tid, w, h

    def draw(self, tid: int, x: int, y: int, w: int, h: int):
        """Draw the result into the currently bound framebuffer at (x, y, w, h) in device pixels (GL origin)."""
        f = self.f
        f.glViewport(x, y, w, h)
        self.blit.bind()
        f.glActiveTexture(GL_TEXTURE0)
        f.glBindTexture(GL_TEXTURE_2D, tid)
        self.blit.setUniformValue1i(self.blit.uniformLocation("tex"), 0)
        self._quad(self.blit)
        f.glBindTexture(GL_TEXTURE_2D, 0)
        self.blit.release()


def benchmark(functions, pipeline: Pipeline, src_tex: int, sw: int, sh: int, ow: int, oh: int, n: int = 10) -> float:
    """Average GPU+CPU ms per frame (with glFinish, so the GPU work is counted)."""
    pipeline.run(src_tex, sw, sh, ow, oh)
    functions.glFinish()
    t0 = time.perf_counter()
    for _ in range(n):
        pipeline.run(src_tex, sw, sh, ow, oh)
    functions.glFinish()
    return (time.perf_counter() - t0) * 1000 / n
