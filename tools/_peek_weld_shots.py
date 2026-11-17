from pathlib import Path

from PIL import Image

for p in sorted(Path(".openchamber/screenshots").glob("*.jpg")):
    with Image.open(p) as im:
        print(p.name, im.size, im.mode)
