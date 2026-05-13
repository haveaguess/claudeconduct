"""One-shot: produce macOS menu bar icons from the source avatar.

- icon-active.png — full-colour 44x44 (retina) for unread state.
- icon-empty-template.png — white silhouette on transparent bg for the
  empty/all-played state. macOS auto-inverts template images for dark/light
  menu bar themes, so this looks correct in both.

Run from the repo root:
    .venv/bin/python assets/generate_template.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

ASSETS = Path(__file__).parent
SOURCE = ASSETS / "icon-source-256.png"
ACTIVE_OUT = ASSETS / "icon-active.png"
TEMPLATE_OUT = ASSETS / "icon-empty-template.png"

MENU_BAR_PX = 44  # retina-sharp at the 22pt menu bar size


def generate_active() -> None:
    img = Image.open(SOURCE).convert("RGBA")
    img.thumbnail((MENU_BAR_PX, MENU_BAR_PX), Image.LANCZOS)
    canvas = Image.new("RGBA", (MENU_BAR_PX, MENU_BAR_PX), (0, 0, 0, 0))
    canvas.paste(img, ((MENU_BAR_PX - img.width) // 2, (MENU_BAR_PX - img.height) // 2), img)
    canvas.save(ACTIVE_OUT)
    print(f"wrote {ACTIVE_OUT}")


def generate_template() -> None:
    """White silhouette of the non-transparent pixels of the source.

    macOS template images: any non-transparent pixel is treated as the icon
    shape. Color is ignored — only alpha matters. We pick white because that's
    the convention.
    """
    img = Image.open(SOURCE).convert("RGBA")
    img.thumbnail((MENU_BAR_PX, MENU_BAR_PX), Image.LANCZOS)
    alpha = img.split()[-1]
    silhouette = Image.new("RGBA", img.size, (255, 255, 255, 0))
    white_layer = Image.new("RGBA", img.size, (255, 255, 255, 255))
    silhouette.paste(white_layer, (0, 0), alpha)

    canvas = Image.new("RGBA", (MENU_BAR_PX, MENU_BAR_PX), (0, 0, 0, 0))
    canvas.paste(
        silhouette,
        ((MENU_BAR_PX - silhouette.width) // 2, (MENU_BAR_PX - silhouette.height) // 2),
        silhouette,
    )
    canvas.save(TEMPLATE_OUT)
    print(f"wrote {TEMPLATE_OUT}")


if __name__ == "__main__":
    generate_active()
    generate_template()
