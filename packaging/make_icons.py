"""Draw the app icon (the ring mark of web/favicon.svg) as icon.png, icon.ico and icon.icns in this folder.

Run once after changing the mark: python packaging/make_icons.py. The files are kept in git, so a build
needs no drawing library.
"""

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
SIZE = 1024
DARK, MINT = (35, 35, 35, 255), (161, 255, 203, 255)     # the colours of web/favicon.svg


def draw(size: int = SIZE) -> Image.Image:
    """The mark on a transparent square: a dark disc (r = 10 of 24) with a mint centre (r = 4.5 of 24)."""
    scale = 4                                              # drawn large, then reduced, for smooth edges
    big = size * scale
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    centre = big / 2
    for radius, colour in ((10 / 24 * big * 1.08, DARK), (4.5 / 24 * big * 1.08, MINT)):
        pen.ellipse((centre - radius, centre - radius, centre + radius, centre + radius), fill=colour)
    return image.resize((size, size), Image.LANCZOS)


def main() -> None:
    icon = draw()
    icon.save(HERE / "icon.png")
    icon.save(HERE / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    icon.save(HERE / "icon.icns")
    for name in ("icon.png", "icon.ico", "icon.icns"):
        print(name, (HERE / name).stat().st_size, "bytes")


if __name__ == "__main__":
    main()
