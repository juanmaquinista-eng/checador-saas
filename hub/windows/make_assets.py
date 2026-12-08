"""Builds the installer icon and bitmaps (run on the build machine; needs Pillow)."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).parent / "assets"
FONT = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"


def font(size):
    try:
        return ImageFont.truetype(FONT, size)
    except OSError:
        return ImageFont.load_default()


def mark(size):
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, size - 1, size - 1), radius=int(size * .22), fill=(16, 24, 39, 255))
    d.rounded_rectangle((int(size * .1), int(size * .1), int(size * .9), int(size * .9)), radius=int(size * .17), fill=(46, 107, 230, 255))
    d.text((size / 2, size / 2), "CI", font=font(int(size * .42)), fill="white", anchor="mm")
    return im


OUT.mkdir(exist_ok=True)
mark(256).save(OUT / "caneit.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
mark(256).save(OUT / "caneit.png")
w = Image.new("RGB", (164, 314))
d = ImageDraw.Draw(w)
for y in range(314):
    k = y / 314
    d.line([(0, y), (164, y)], fill=(int(16 + 10 * k), int(24 + 20 * k), int(39 + 60 * k)))
m = mark(72)
w.paste(m, (46, 70), m)
d.text((82, 172), "CANE-IT", font=font(20), fill="white", anchor="mm")
d.text((82, 196), "ATTENDANCE HUB", font=font(10), fill=(160, 176, 201), anchor="mm")
w.save(OUT / "wizard.bmp")
h = Image.new("RGB", (150, 57), (255, 255, 255))
m = mark(42)
h.paste(m, (100, 7), m)
h.save(OUT / "header.bmp")
