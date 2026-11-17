import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
from PIL import Image

root = Path(__file__).resolve().parents[1]
out = root / ".promo_tmp" / "crops"
out.mkdir(parents=True, exist_ok=True)
src = root / "docs" / "宣传页" / "shots" / "bom.png"
img = Image.open(src)
print(img.size)
img.crop((0, 90, 940, 820)).save(out / "promo_left.png")
img.crop((0, 1480, 2880, 1640)).resize((1440, 80)).save(out / "promo_dock.png")
