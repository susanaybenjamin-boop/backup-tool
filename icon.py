"""Icono del programa: un disco con una marca de verificacion."""

from PIL import Image, ImageDraw


def draw_icon(size, color="#1f9d63"):
    k = 4  # se dibuja grande y se reduce para suavizar bordes
    n = size * k
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([n * .04, n * .04, n * .96, n * .96], radius=n * .24, fill=color)
    d.line([(n * .27, n * .52), (n * .44, n * .69), (n * .74, n * .34)], fill="white",
           width=int(n * .11), joint="curve")
    for x, y in ((.27, .52), (.74, .34)):
        r = n * .055
        d.ellipse([n * x - r, n * y - r, n * x + r, n * y + r], fill="white")
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    draw_icon(256).save("app.ico", sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
