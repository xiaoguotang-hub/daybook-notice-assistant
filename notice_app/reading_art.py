"""Artwork for the native WeChat reading notice. No chat or user data."""
from __future__ import annotations

from functools import lru_cache
from math import cos, sin, pi, sqrt
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Paper, ink, secondary text, signal.
PALETTES = {
    "rhine": ("#f3f2ee", "#0a100f", "#334139", "#bfe252"),
    "orbit": ("#111412", "#f3f5ef", "#cff95e", "#cff95e"),
    "folio": ("#faf7ef", "#201f19", "#af3524", "#d64b30"),
    "blue": ("#193bed", "#ffffff", "#ffffff", "#ffffff"),
    "garden": ("#fff6ec", "#193f3d", "#a83242", "#d7484a"),
    "tide": ("#101015", "#f3f5ef", "#d5ff00", "#d5ff00"),
    "farwave": ("#f6ecd6", "#17182c", "#164f50", "#f34c2e"),
}
WIDTH, HEIGHT = 392, 96
# Supersample line art so the native window stays sharp on high-DPI displays.
S = 3


@lru_cache(maxsize=12)
def _font(size, face):
    root = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for candidate in (face, "msyh.ttc", "simhei.ttf", "simsun.ttc"):
        try:
            return ImageFont.truetype(str(root / candidate), size * S)
        except OSError:
            pass
    raise OSError("No Chinese system font available")


def _art(theme):
    paper, ink, _, accent = PALETTES[theme]
    art = Image.new("RGB", (S * HEIGHT, S * HEIGHT), paper)
    pen = ImageDraw.Draw(art)

    def coords(points):
        return [(round(x*S), round(y*S)) for x, y in points]

    def line(points, color, width=1):
        pen.line(coords(points), color, max(1, round(width*S)), joint="curve")

    def fill(points, color):
        pen.polygon(coords(points), color)

    def dot(x, y, r, color, outline=None):
        pen.ellipse(coords([(x-r,y-r),(x+r,y+r)]), color, outline, width=S)

    def star(x, y, r, color):
        fill([(x+r*cos(i*pi/4)*(0.34 if i%2 else 1),
               y+r*sin(i*pi/4)*(0.34 if i%2 else 1)) for i in range(8)], color)

    if theme == "rhine":
        for k in range(0, 97, 16):
            line([(k,0),(k,96)], "#d7d7cf", .6)
            line([(0,k),(96,k)], "#d7d7cf", .6)
        line([(-5,47),(98,98)], ink, .65)
        line([(-4,98),(98,47)], ink, .65)
        fill([(48,16),(78,31),(48,46),(18,31)], "#586058")
        fill([(18,31),(48,46),(48,81),(18,66)], ink)
        fill([(48,46),(78,31),(78,66),(48,81)], accent)
        line([(48,16),(78,31),(78,66),(48,81),(18,66),(18,31),(48,16)],ink)
        line([(28,54),(38,59)], paper, 1.6)
        line([(33,51),(33,62)], paper, 1.6)
        pen.rectangle((68*S,20*S,84*S,36*S), outline="#ff9012", width=4*S)
    elif theme == "orbit":
        for x,y,r in [(17,22,4),(73,71,3),(34,81,2),(81,33,1),(58,11,1)]:
            star(x,y,r,ink)

        def orbit(i):
            t = i*pi/80
            return 48+45*cos(t)+5*sin(t), 48-19*cos(t)+11*sin(t)
        line([orbit(i) for i in range(80,161)], "#718160")
        dot(48,48,29,paper,"#556246")
        for y in range(-27,29,3):
            w = sqrt(29**2-y*y)
            for x in range(-int(w), int(w)+1, 3):
                dot(48+x,48+y+3*(1-(x/w)**2), max(.35,1.12-.018*(x+y)), accent)
        line([orbit(i) for i in range(81)], accent,1.4)
        dot(*orbit(15),3,accent)
    elif theme in {"garden","folio"}:
        garden = theme == "garden"
        if garden:
            dot(49,52,36,"#f3e2c9","#c89a65")
            dot(49,52,33,paper,ink)
            dot(55,42,18,"#f7a49c")
        else:
            dot(55,42,27,accent)
            for x,y,r in [(16,27,8),(27,18,5),(35,31,5)]:
                line([(x-r,y-2),(x,y+1),(x+r,y-4)],"#193f3d",1.5)
            line([(43,43),(96,43)],paper,1.3)
            line([(12,49),(63,49)],paper,.8)
        for i,c in enumerate(("#c3c7af","#82aaa0","#437671","#173e3b")):
            ridge = [(x,58+9*i+8*sin(x*.064+i*1.4)+2*cos(x*.27+i)) for x in range(99)]
            fill(ridge+[(98,96),(0,96)],c)
            line([(x,y+3) for x,y in ridge], "#efe3c0",.4)
        if garden:
            mask = Image.new("L", art.size)
            ImageDraw.Draw(mask).ellipse(coords([(16,19),(82,85)]),255)
            frame = Image.new("RGB",art.size,paper)
            ImageDraw.Draw(frame).ellipse(coords([(13,16),(85,88)]),outline="#b67957",width=2)
            frame.paste(art,mask=mask)
            art = frame
            pen = ImageDraw.Draw(art)
            line([(2,19),(22,25),(34,35),(49,36)],ink,1.7)
            for x,y,r in [(16,21,5),(23,30,4),(34,30,6),(43,37,4),(28,15,3)]:
                for j in range(5):
                    dot(x+r*cos(j*1.257),y+r*sin(j*1.257),r*.72,accent)
                dot(x,y,r*.44,"#ffe39d")
    elif theme == "blue":
        for k in range(6,96,14):
            line([(k,6),(k,90)], "#405df1",.55)
            line([(6,k),(90,k)], "#405df1",.55)
        for i in range(22):
            line([(x,46+17*sin(x*.079+i*.1)+.92*(i-10)*cos(.06*x))
                  for x in range(2,97)], "#eef9ff", .8)
        for x,y in [(13,17),(85,78)]:
            line([(x-4,y),(x+4,y)],ink)
            line([(x,y-4),(x,y+4)],ink)
    elif theme == "tide":
        for x in range(9,92,4):
            line([(x,16),(x,11 if x%20==9 else 14)],"#9799aa")
            line([(x,80),(x,85 if x%20==9 else 82)],"#9799aa")
        for i,c in enumerate(("#ff5931",accent)):
            for x in range(9,92,3):
                h = 1+26*sin(.46+x*.058+i*.6)**6*sin(x*pi/96)
                line([(x,48-h),(x,48+h)],c,1.8)
        line([(49,18),(49,78)],ink,.7)
        fill([(45,15),(53,15),(49,21)],ink)
    else:  # farwave
        dot(67,32,18,"#ffbb23")
        for i,c in enumerate(("#f34c2e","#ff9d28","#f5c532","#55c5d3","#107160",ink)):
            line([(x,46+6*i-22*cos(x*pi/95)) for x in range(97)],c,6.25)
        star(31,17,9,ink)
        star(17,73,5,accent)
    return art


def render_notice(theme, number, total, retry=False, scale=1.0, *, waiting=False):
    theme = theme if theme in PALETTES else "rhine"
    paper, ink, secondary, accent = PALETTES[theme]
    image = Image.new("RGB", (WIDTH*S,HEIGHT*S),paper)
    image.paste(_art(theme))
    pen = ImageDraw.Draw(image)
    if theme == "rhine":
        pen.line((96*S,0,96*S,96*S),ink,S)
    if theme == "folio":
        for y in (8,11):
            pen.line((112*S,y*S,372*S,y*S), "#907a5e",2)
    serif = theme in {"folio","garden"}
    face = "simsun.ttc" if serif else "msyhbd.ttc"
    title = "正在等待微信主窗口" if waiting else ("微信补读中" if retry else "正在读取微信")
    message = "请打开并登录微信" if waiting else "请勿操作鼠标和键盘"
    try:
        heading, body = _font(14,face), _font(23,face)
    except OSError:
        # English Windows can lack the optional Simplified Chinese fonts.
        title = "Waiting for WeChat" if waiting else "Reading WeChat"
        message = "Open WeChat and sign in" if waiting else "Avoid mouse and keyboard"
        heading, body = _font(14,"segoeui.ttf"), _font(19,"segoeuib.ttf")
    pen.text((112*S,30*S),title,secondary,
             font=heading,anchor="lm",stroke_width=int(serif))
    pen.text((372*S,30*S),f"{number:02d} / {total:02d}",secondary,
             font=_font(15,"consolab.ttf"),anchor="rm")
    pen.text((111*S,59*S),message,ink,
             font=body,anchor="lm",stroke_width=2 if serif else 0)
    start, end, y = 112*S,372*S,82*S
    pen.line((start,y,end,y),ink,1)
    if not waiting:
        pen.line((start,y,start+round((end-start)*number/total),y),accent,3*S)
    border = {"rhine":ink,"orbit":"#6b7857","tide":"#606071","blue":"#aabaff",
              "garden":"#ba805c","folio":"#a38d6f","farwave":ink}
    pen.rectangle((0,0,WIDTH*S-1,HEIGHT*S-1),outline=border[theme],width=S)
    return image.resize((round(WIDTH*scale),round(HEIGHT*scale)),Image.Resampling.LANCZOS)
