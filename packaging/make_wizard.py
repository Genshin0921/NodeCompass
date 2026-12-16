"""Draw the Windows wizard panels at 3x scale with the application artwork."""
from math import sin, cos, pi
from pathlib import Path
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPen, QRadialGradient


def render(output, small):
    width, height = (165, 165) if small else (492, 942)
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)
    logo = QImage(str(Path(__file__).resolve().parents[1] / "src/proxy_manager/assets/app.png"))
    if logo.isNull():
        raise ValueError("Missing logo")
    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        if not small:
            sky = QLinearGradient(0, 0, width, height)
            for t, color in ((0, "#f2faff"), (.42, "#a4d0ff"), (.74, "#d5f6ff"), (1, "#a3e8e7")):
                sky.setColorAt(t, QColor(color))
            p.fillRect(image.rect(), sky)
            p.translate(width/2, height*.45)
            p.setPen(QPen(QColor(255,255,255,145), 3))
            for x,y,r in ((-310,420,410), (248,-408,329), (0,0,320), (0,0,202)):
                sheen = QRadialGradient(x,y,r)
                sheen.setColorAt(0, QColor(20,120,255,18))
                sheen.setColorAt(.92, QColor(255,255,255,45))
                sheen.setColorAt(1, QColor(255,255,255,135))
                p.setBrush(sheen)
                p.drawEllipse(QPointF(x,y),r,r)
            for i in range(60):
                angle = 2*pi*i/60
                v = QPointF(sin(angle),-cos(angle))
                p.setPen(QPen(QColor(37,111,202,175 if i%5==0 else 90), 4 if i%5==0 else 2))
                p.drawLine(v*186,v*(164 if i%5==0 else 176))
            p.setPen(QPen(QColor("white"),4))
            p.setBrush(QColor("#1173fa"))
            p.drawEllipse(QPointF(118,-164),13,13)
            p.setBrush(QColor(255,255,255,190))
            p.drawRoundedRect(QRectF(-120,-120,240,240),62,62)
            p.drawImage(QRectF(-88,-88,176,176),logo)
        else:
            p.drawImage(QRectF(18,18,129,129),logo)
    if not image.save(str(output)):
        raise OSError(output)


if __name__ == "__main__":
    render(Path(sys.argv[1]) / "wizard.bmp", False)
    render(Path(sys.argv[1]) / "header.bmp", True)
