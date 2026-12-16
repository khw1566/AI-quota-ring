"""Render the project's geometric icon in PNG, multi-resolution ICO and SVG."""
from pathlib import Path
import math
from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "assets"
OUT.mkdir(exist_ok=True)


def svg_arc(radius, start, end):
    def point(angle):
        return 256 + radius * math.cos(math.radians(angle)), 256 + radius * math.sin(math.radians(angle))
    a, b = point(start), point(end)
    return f'M {a[0]:.3f} {a[1]:.3f} A {radius} {radius} 0 {int(end-start>180)} 1 {b[0]:.3f} {b[1]:.3f}'


for paused in (False, True):
    size = 1024
    scale = size / 512
    image = Image.new("RGBA", (size, size))
    d = ImageDraw.Draw(image)
    def rect(box, radius, color):
        d.rounded_rectangle(tuple(v*scale for v in box), radius=radius*scale, fill=color)
    def circle(radius, width, color):
        d.ellipse(tuple(v*scale for v in (256-radius,256-radius,256+radius,256+radius)), outline=color, width=round(width*scale))
    def arc(radius, width, start, end, color):
        # Pillow strokes sit inside their bounds; center them on the SVG path.
        r = radius + width/2
        d.arc(tuple(v*scale for v in (256-r,256-r,256+r,256+r)),start,end,fill=color,width=round(width*scale))
        for angle in (start,end):
            x,y=256+radius*math.cos(math.radians(angle)),256+radius*math.sin(math.radians(angle))
            d.ellipse(tuple(v*scale for v in (x-width/2,y-width/2,x+width/2,y+width/2)),fill=color)
    rect((8,8,504,504),112,"#161d29")
    circle(164,44,"#334052")
    arc(164,44,-90,210,"#3ed6b0")
    elements=['<rect x="8" y="8" width="496" height="496" rx="112" fill="#161d29"/>',
              '<circle cx="256" cy="256" r="164" fill="none" stroke="#334052" stroke-width="44"/>',
              f'<path d="{svg_arc(164,-90,210)}" fill="none" stroke="#3ed6b0" stroke-width="44" stroke-linecap="round"/>']
    if paused:
        for x in (207,270):
            rect((x,199,x+35,313),12,"#f5bd60")
            elements.append(f'<rect x="{x}" y="199" width="35" height="114" rx="12" fill="#f5bd60"/>')
    else:
        circle(99,32,"#334052")
        arc(99,32,-90,150,"#f5bd60")
        d.ellipse(tuple(v*scale for v in (230,230,282,282)),fill="#edf5ff")
        elements.extend(['<circle cx="256" cy="256" r="99" fill="none" stroke="#334052" stroke-width="32"/>',
                         f'<path d="{svg_arc(99,-90,150)}" fill="none" stroke="#f5bd60" stroke-width="32" stroke-linecap="round"/>',
                         '<circle cx="256" cy="256" r="26" fill="#edf5ff"/>'])
    name = "app-paused" if paused else "app"
    image = image.resize((256,256),Image.Resampling.LANCZOS)
    image.save(OUT / f"{name}.png")
    image.save(OUT / f"{name}.ico",sizes=[(16,16),(20,20),(24,24),(32,32),(40,40),(48,48),(64,64),(128,128),(256,256)])
    (OUT / f"{name}.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'+''.join(elements)+'</svg>',encoding="utf-8")
