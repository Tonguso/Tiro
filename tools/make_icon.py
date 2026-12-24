"""Draw src/tiro.ico (dev-time only; the build just copies the .ico). Run: python -I tools/make_icon.py"""
from pathlib import Path
from PIL import Image, ImageDraw

S = 1024
img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((40, 40, S - 40, S - 40), radius=180, fill=(20, 20, 23, 255))
amber = (224, 168, 74, 255)
# play triangle, slightly left-weighted
d.polygon([(370, 270), (370, 700), (740, 485)], fill=amber)
# a short stroke under it: Tiro's shorthand line, doubling as a subtitle bar
d.rounded_rectangle((300, 780, 724, 816), radius=18, fill=(232, 228, 220, 255))
out = Path(__file__).resolve().parent.parent / 'src' / 'tiro.ico'
img.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
img.resize((256, 256), Image.LANCZOS).save(out.with_suffix('.png'))
print(out)
