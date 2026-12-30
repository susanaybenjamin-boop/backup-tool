"""Icono del programa y del vigilante: un cuadrado con un simbolo segun el estado."""

from PIL import Image, ImageDraw

DOT = .001
SYMBOLS = {  # trazos en proporcion al tamano
    "ok": [[(.27, .52), (.44, .69), (.74, .34)]],
    "busy": [[(.5, .72), (.5, .29)], [(.31, .47), (.5, .28), (.69, .47)]],
    "paused": [[(.38, .32), (.38, .68)], [(.62, .32), (.62, .68)]],
    "avisos": [[(.5, .27), (.5, .55)], [(.5, .73), (.5, .73 + DOT)]],
    "error": [[(.33, .33), (.67, .67)], [(.67, .33), (.33, .67)]],
}


def draw_icon(size, color="#1f9d63", symbol="ok"):
    k = 4  # se dibuja grande y se reduce para suavizar bordes
    n = size * k
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([n * .04, n * .04, n * .96, n * .96], radius=n * .24, fill=color)
    r = n * .058
    for stroke in SYMBOLS[symbol]:
        d.line([(n * x, n * y) for x, y in stroke], fill="white", width=int(r * 2), joint="curve")
        for x, y in stroke:
            d.ellipse([n * x - r, n * y - r, n * x + r, n * y + r], fill="white")
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    draw_icon(256).save("app.ico", sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
