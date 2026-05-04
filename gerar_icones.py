"""Gera icon-192.png e icon-512.png para o PWA.

Design:
    - Fundo navy com leve gradiente (cor do tema)
    - Quadrado arredondado com borda dourada fina
    - "TCU" grande em serifa (Georgia Bold) — ar institucional
    - Linha dourada
    - "FGTS" em caixa-alta pequena abaixo
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent / "web" / "static"
NAVY = (11, 61, 98)          # #0b3d62
NAVY_DARK = (6, 37, 62)
GOLD = (212, 160, 23)        # #d4a017
WHITE = (255, 255, 255)


def _gradient(size: int) -> Image.Image:
    """Fundo com gradiente vertical suave navy → navy-dark."""
    img = Image.new("RGB", (size, size), NAVY)
    px = img.load()
    for y in range(size):
        t = y / size
        r = int(NAVY[0] * (1 - t) + NAVY_DARK[0] * t)
        g = int(NAVY[1] * (1 - t) + NAVY_DARK[1] * t)
        b = int(NAVY[2] * (1 - t) + NAVY_DARK[2] * t)
        for x in range(size):
            px[x, y] = (r, g, b)
    return img


def gerar(size: int, out_path: Path) -> None:
    # Canvas RGBA com fundo transparente
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Quadrado arredondado com gradiente
    radius = int(size * 0.18)
    bg = _gradient(size).convert("RGBA")
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size - 1, size - 1), radius=radius, fill=255
    )
    img.paste(bg, (0, 0), mask)

    # Borda dourada fina
    border = max(2, size // 96)
    draw.rounded_rectangle(
        (border // 2, border // 2, size - 1 - border // 2, size - 1 - border // 2),
        radius=radius,
        outline=GOLD,
        width=border,
    )

    # "TCU" em serifa bold, centrado
    font_tcu = ImageFont.truetype("C:/Windows/Fonts/georgiab.ttf", int(size * 0.38))
    texto = "TCU"
    bbox = draw.textbbox((0, 0), texto, font=font_tcu)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = (size - tw) // 2 - bbox[0]
    ty = int(size * 0.28) - bbox[1]
    draw.text((tx, ty), texto, font=font_tcu, fill=WHITE)

    # Linha dourada horizontal
    line_y = int(size * 0.73)
    line_w = int(size * 0.45)
    line_h = max(2, size // 120)
    draw.rectangle(
        ((size - line_w) // 2, line_y, (size + line_w) // 2, line_y + line_h),
        fill=GOLD,
    )

    # "FGTS" pequeno abaixo
    font_sub = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", int(size * 0.14))
    sub = "FGTS"
    bbox2 = draw.textbbox((0, 0), sub, font=font_sub)
    sw = bbox2[2] - bbox2[0]
    sx = (size - sw) // 2 - bbox2[0]
    sy = int(size * 0.78) - bbox2[1]
    draw.text((sx, sy), sub, font=font_sub, fill=GOLD)

    img.save(out_path, "PNG")
    print(f"[ok] {out_path.name} ({size}x{size})")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    gerar(512, OUT / "icon-512.png")
    gerar(192, OUT / "icon-192.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
