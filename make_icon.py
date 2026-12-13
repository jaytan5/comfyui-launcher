"""Build the launcher icon from the same simple geometry as logo.svg."""
import math
from pathlib import Path

from PIL import Image, ImageDraw

BASE = Path(__file__).resolve().parent
OUTPUT = BASE / "static"
SIZE = 1024

image = Image.new("RGBA", (SIZE, SIZE))
draw = ImageDraw.Draw(image)
draw.rounded_rectangle((28, 28, 996, 996), radius=242, fill="#172019")
mask = Image.new("L", image.size)
ImageDraw.Draw(mask).rounded_rectangle((62, 62, 962, 962), radius=210, fill=255)
gradient = Image.new("RGBA", image.size)
pixels = ImageDraw.Draw(gradient)
for y in range(SIZE):
    t = y / (SIZE - 1)
    color = tuple(round(a + (b - a) * t) for a, b in zip((213, 255, 151), (163, 222, 80)))
    pixels.line((0, y, SIZE, y), fill=(*color, 255))
image.paste(gradient, (0, 0), mask)
draw = ImageDraw.Draw(image)
draw.arc((266, 254, 758, 746), start=40, end=320, fill="#19231a", width=124)
# Pillow strokes sit inside the arc bounds; cap their centerline explicitly.
for angle in (40, 320):
    radians = math.radians(angle)
    x, y = 512 + 184 * math.cos(radians), 500 + 184 * math.sin(radians)
    draw.ellipse((x - 62, y - 62, x + 62, y + 62), fill="#19231a")
draw.ellipse((753, 469, 815, 531), fill="#19231a")
image.save(OUTPUT / "launcher.ico", sizes=[(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)])
image.resize((256, 256), Image.Resampling.LANCZOS).save(OUTPUT / "launcher-icon.png")
print(OUTPUT / "launcher.ico")
