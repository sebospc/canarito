#!/usr/bin/env python3
"""Draws the README images in Canarito's colors: python3 docs/images.py"""
import base64
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGE, SURFACE, LINE = "#0E1517", "#172226", "#26353A"
TEXT, SUB, TEAL, TILE = "#E4ECEC", "#9DB0B2", "#56C2B6", "#123A3A"
CANARY, CORAL = "#F5C842", "#F08A6E"
BIRD = "M8 64 C27 72 33 40 57 33 C70 29 79 34 84 41 L95 44 L84 49 C80 65 63 75 40 73"
SANS = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
# Fonts linked from an SVG shown as <img> never load, so the wordmark's face goes inline.
DISPLAY_FONT = base64.b64encode((HERE / "fonts/bricolage-grotesque.woff2").read_bytes()).decode()
DISPLAY = "'Bricolage Grotesque', " + SANS


def svg(width, height, body, label, with_font=False, shift_up=0):
    font = (f"<style>@font-face{{font-family:'Bricolage Grotesque';font-weight:200 800;"
            f"src:url(data:font/woff2;base64,{DISPLAY_FONT}) format('woff2')}}</style>") if with_font else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
            f'height="{height}" role="img" aria-label="{label}">{font}'
            f'<rect width="{width}" height="{height}" rx="28" fill="{PAGE}"/>'
            f'<g transform="translate(0 {-shift_up})">{body}</g></svg>\n')


def text(x, y, content, size=22, color=TEXT, weight=400, anchor="start", family=SANS):
    return (f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
            f'fill="{color}" text-anchor="{anchor}">{content}</text>')


def bird(x, y, size, stroke=10):
    scale = size / 100
    return (f'<g transform="translate({x} {y}) scale({scale})"><path d="{BIRD}" fill="none" stroke="{CANARY}" '
            f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round"/></g>')


def box(x, y, w, h, fill=SURFACE, stroke=LINE, radius=18):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" fill="{fill}" stroke="{stroke}" stroke-width="2"/>'


def line(points, color=CANARY, width=3, dashed=False):
    dash = ' stroke-dasharray="2 9"' if dashed else ""
    path = " ".join(f"{x},{y}" for x, y in points)
    return (f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="{width}" '
            f'stroke-linecap="round" stroke-linejoin="round"{dash}/>')


def arrow_head(x, y, color=CANARY):
    return f'<path d="M{x - 11} {y - 7} L{x} {y} L{x - 11} {y + 7}" fill="none" stroke="{color}" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>'


def icon(kind, x, y, color=TEXT, scale=1):
    """Line icons on a 40 px grid, the same stroke weight as the bird's small drawing."""
    common = f'fill="none" stroke="{color}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"'
    shapes = {
        "phone": '<rect x="11" y="3" width="18" height="34" rx="4"/><path d="M17 32h6"/>',
        "laptop": '<rect x="7" y="8" width="26" height="18" rx="2"/><path d="M3 32h34"/>',
        "desktop": '<rect x="4" y="6" width="32" height="22" rx="2"/><path d="M15 35h10M20 28v7"/>',
        "home": '<path d="M5 19 L20 6 L35 19"/><path d="M9 16v18h22V16"/><circle cx="20" cy="24" r="3.5"/>',
        "script": '<rect x="4" y="7" width="32" height="26" rx="3"/><path d="M11 16l5 4-5 4M19 26h9"/>',
        "watch": '<rect x="11" y="10" width="18" height="20" rx="5"/><path d="M15 10l1-6h8l1 6M15 30l1 6h8l1-6"/>',
        "pin": '<path d="M20 36s-11-10-11-18a11 11 0 0 1 22 0c0 8-11 18-11 18z"/><circle cx="20" cy="18" r="4"/>',
        "bell": '<path d="M10 27V19a10 10 0 0 1 20 0v8l2.5 3.5h-25zM16.5 34.5a3.5 3.5 0 0 0 7 0"/>',
        "chip": '<rect x="9" y="9" width="22" height="22" rx="3"/><path d="M15 3v6M25 3v6M15 31v6M25 31v6M3 15h6M3 25h6M31 15h6M31 25h6"/>',
    }
    return f'<g transform="translate({x} {y}) scale({scale})" {common}>{shapes[kind]}</g>'


def quake(cx, cy):
    rings = "".join(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{CORAL}" stroke-width="2.5" '
                    f'opacity="{o}"/>' for r, o in ((14, 1), (28, .6), (42, .3)))
    return rings + f'<circle cx="{cx}" cy="{cy}" r="5" fill="{CORAL}"/>'


def banner():
    seismogram = [(70, 290), (430, 290), (450, 282), (466, 300), (482, 262), (498, 318), (514, 248),
                  (530, 330), (546, 270), (562, 306), (578, 280), (600, 294), (630, 288), (1130, 290)]
    # The canarito.app icon as it is: page-colored tile, bird at the small-size stroke.
    app_icon = (f'<rect x="70" y="56" width="148" height="148" rx="34" fill="{PAGE}" stroke="{LINE}" stroke-width="2"/>'
                + bird(82.4, 68, 124, stroke=14))
    body = (app_icon
            + text(250, 150, "Canarito", 96, TEXT, 800, family=DISPLAY)
            + text(254, 205, "Earthquake early warnings on any device you own.", 30, SUB)
            + line(seismogram, TEAL, 2.5) + text(1130, 330, "Avisos de sismo · open source", 20, SUB, anchor="end"))
    return svg(1200, 360, body, "Canarito: earthquake early warnings on any device you own", with_font=True)


STRINGS = {
    "en": {
        "quake": "Quake", "detects": "detects it with", "phones": "real Android phones",
        "server": "Canarito server", "server_1": "listens where you are,", "server_2": "with no Android",
        "app": "Canarito app", "app_1": "on your iPhone",
        "computer": "Your computer, optional", "receptors": (("home", "Bogotá"), ("parents", "Cali")),
        "receptor": "Receptor “{}”", "thinks": "thinks it is in {}", "private": "your private", "link": "link",
        "devices": ("Android", "Laptop browser", "Desktop app", "Home Assistant", "Your script"),
        "mesh_1": "On an iPhone, install the app and accept: the Canarito server does the rest.",
        "mesh_2": "For any other device, run a receptor on your computer and subscribe the device to your ntfy link.",
        "mesh_alt": "Quake, Google, the Canarito server and the iPhone app; or receptors on your computer, ntfy, and any device that subscribes",
        "panels": (("Install ntfy", "Free on iPhone, Android and the web."),
                   ("Subscribe to your link", "canarito.py setup prints it."),
                   ("Leave it be", "The next alert rings it.")),
        "same_1": "Same link on every device,", "same_2": "and share it with family.", "now": "now",
        "connect_alt": "Install ntfy, subscribe to your link, and the next alert arrives on that device",
        "warn_top": "The shaking travels about 3.5 km/s. The alert reached a test phone 18.8 s after the quake began.",
        "early": "{} s to take cover", "late": "none, shaking came {} s before", "alert": "alert",
        "warn_bottom": "Useful from about 80 km. For the quake right under you, no system can help.",
        "warn_alt": "Warning time by distance: none at 20 and 50 km, about 10 s at 100 km, 38 s at 200 km, 67 s at 300 km",
    },
    "es": {
        "quake": "Sismo", "detects": "lo detecta con", "phones": "celulares Android reales",
        "server": "Servidor de Canarito", "server_1": "escucha donde estás,", "server_2": "sin ningún Android",
        "app": "App de Canarito", "app_1": "en tu iPhone",
        "computer": "Tu computador, opcional", "receptors": (("casa", "Bogotá"), ("papás", "Cali")),
        "receptor": "Receptor “{}”", "thinks": "cree que está en {}", "private": "tu enlace", "link": "privado",
        "devices": ("Android", "Navegador", "App de escritorio", "Home Assistant", "Tu script"),
        "mesh_1": "En un iPhone, instala la app y acepta: del resto se encarga el servidor de Canarito.",
        "mesh_2": "Para cualquier otro aparato, pon un receptor en tu computador y suscribe el aparato a tu enlace de ntfy.",
        "mesh_alt": "Sismo, Google, el servidor de Canarito y la app del iPhone; o receptores en tu computador, ntfy y cualquier aparato suscrito",
        "panels": (("Instala ntfy", "Gratis en iPhone, Android y la web."),
                   ("Suscríbete a tu enlace", "canarito.py setup te lo da."),
                   ("Y listo", "El próximo aviso suena ahí.")),
        "same_1": "El mismo enlace en cada aparato,", "same_2": "y compártelo con tu familia.", "now": "ahora",
        "connect_alt": "Instala ntfy, suscríbete a tu enlace y el próximo aviso llega a ese aparato",
        "warn_top": "El temblor viaja a unos 3,5 km/s. El aviso llegó a un celular de prueba 18,8 s después de empezar el sismo.",
        "early": "{} s para protegerte", "late": "nada, el temblor llegó {} s antes", "alert": "aviso",
        "warn_bottom": "Sirve desde unos 80 km. Para el sismo justo debajo de ti, ningún sistema alcanza.",
        "warn_alt": "Tiempo de aviso por distancia: nada a 20 y 50 km, unos 10 s a 100 km, 38 s a 200 km, 67 s a 300 km",
    },
}


def link_preview(line_text):
    """1200x630 card shown when someone shares canarito.app. Rendered to PNG for the site."""
    app_icon = (f'<rect x="96" y="150" width="168" height="168" rx="38" fill="{PAGE}" stroke="{LINE}" stroke-width="2"/>'
                + bird(110, 164, 140, stroke=14))
    body = (app_icon + text(300, 262, "Canarito", 112, TEXT, 800, family=DISPLAY)
            + text(100, 420, line_text, 40, SUB)
            + text(100, 540, "canarito.app", 28, TEAL, 700))
    return svg(1200, 630, body, line_text, with_font=True).replace('rx="28" fill', 'rx="0" fill', 1)


def mesh(t):
    out = []
    # Google side
    out.append(quake(84, 250))
    out.append(text(84, 320, t["quake"], 20, SUB, anchor="middle"))
    out.append(box(150, 200, 196, 100))
    out.append(text(248, 242, "Google", 24, TEXT, 700, anchor="middle"))
    out.append(text(248, 272, t["detects"], 17, SUB, anchor="middle"))
    out.append(text(248, 292, t["phones"], 17, SUB, anchor="middle"))
    out.append(line([(132, 250), (144, 250)], CORAL) + arrow_head(146, 250, CORAL))
    # The default: the Canarito server to the iPhone app
    out.append(box(396, 96, 330, 112, fill=TILE, stroke=TEAL, radius=22))
    out.append(bird(414, 122, 56, stroke=12))
    out.append(text(486, 138, t["server"], 21, TEXT, 700))
    out.append(text(486, 164, t["server_1"], 17, SUB))
    out.append(text(486, 186, t["server_2"], 17, SUB))
    out.append(line([(346, 250), (372, 250), (372, 152), (388, 152)]) + arrow_head(390, 152))
    out.append(box(778, 96, 374, 112, fill=SURFACE, stroke=CANARY, radius=22))
    out.append(icon("phone", 800, 124, TEXT, scale=1.4))
    out.append(text(872, 146, t["app"], 22, TEXT, 700))
    out.append(text(872, 174, t["app_1"], 17, SUB))
    out.append(line([(726, 140), (770, 140)]) + arrow_head(772, 140))
    # The optional way: your computer with two receptors
    out.append(box(396, 240, 330, 264, fill="none", stroke=LINE, radius=22))
    out.append(icon("laptop", 414, 250, TEAL))
    out.append(text(462, 278, t["computer"], 20, TEAL, 700))
    for (name, city), top in zip(t["receptors"], (302, 400)):
        out.append(box(420, top, 282, 88, fill=TILE, stroke=TILE))
        out.append(bird(434, top + 20, 44, stroke=12))
        out.append(text(490, top + 36, t["receptor"].format(name), 19, TEXT, 700))
        out.append(icon("pin", 488, top + 48, SUB, scale=.6))
        out.append(text(514, top + 68, t["thinks"].format(city), 17, SUB))
        out.append(line([(372, 250), (372, top + 44), (412, top + 44)]) + arrow_head(414, top + 44))
        out.append(line([(702, top + 44), (740, top + 44), (740, 395), (770, 395)]) + arrow_head(772, 395))
    out.append(line([(726, 264), (754, 264), (754, 176), (770, 176)]) + arrow_head(772, 176))
    # ntfy
    out.append(box(778, 337, 140, 116, fill=SURFACE, stroke=CANARY))
    out.append(text(848, 383, "ntfy", 26, TEXT, 700, anchor="middle"))
    out.append(text(848, 411, t["private"], 16, SUB, anchor="middle"))
    out.append(text(848, 431, t["link"], 16, SUB, anchor="middle"))
    # Anything that listens
    kinds = ("phone", "laptop", "desktop", "home", "script")
    for index, (kind, label) in enumerate(zip(kinds, t["devices"])):
        y = 247 + index * 56
        out.append(line([(918, 395), (956, 395), (956, y + 20), (980, y + 20)], CANARY, 2.5) + arrow_head(982, y + 20))
        out.append(icon(kind, 992, y, TEXT))
        out.append(text(1042, y + 27, label, 18, TEXT))
    out.append(text(48, 560, t["mesh_1"], 19, SUB))
    out.append(text(48, 588, t["mesh_2"], 19, SUB))
    return svg(1200, 556, "".join(out), t["mesh_alt"], shift_up=64)


def connect(t):
    out = []
    for index, (title, sub) in enumerate(t["panels"]):
        x = 48 + index * 380
        out.append(box(x, 100, 344, 300))
        out.append(text(x + 28, 360, title, 23, TEXT, 700))
        out.append(text(x + 28, 386, sub, 17, SUB))
        if index < 2:
            out.append(line([(x + 352, 250), (x + 372, 250)], CANARY) + arrow_head(x + 374, 250))
    # 1: the devices that run ntfy
    for offset, kind in enumerate(("phone", "laptop", "desktop", "watch")):
        out.append(icon(kind, 92 + offset * 66, 190, TEXT))
    # 2: the link field
    out.append(box(456, 176, 296, 64, fill=PAGE, stroke=CANARY, radius=12))
    out.append(text(476, 216, "ntfy.sh/canarito-3f9a…", 21, TEXT))
    out.append(text(476, 282, t["same_1"], 17, SUB))
    out.append(text(476, 304, t["same_2"], 17, SUB))
    # 3: the notification as it arrives. It comes from the ntfy app, so ntfy's bell, not our bird.
    out.append(box(830, 150, 300, 120, fill="#24343A", stroke="#24343A", radius=20))
    out.append('<rect x="846" y="168" width="44" height="44" rx="11" fill="#317F6F"/>' + icon("bell", 848, 170, TEXT))
    out.append(text(904, 186, "Alerta de sismo", 18, TEXT, 700))
    out.append(text(1114, 186, t["now"], 15, SUB, anchor="end"))
    out.append(text(904, 214, "Sismo M4.5 cerca de tu zona.", 17, TEXT))
    out.append(text(904, 238, "Protégete ahora.", 17, TEXT))
    return svg(1200, 388, "".join(out), t["connect_alt"], shift_up=52)


def install():
    """Only the README shows it, so it is only in English."""
    panels = (("Install", "Free, on the App Store."),
              ("Accept", "Read what the server keeps first."),
              ("It works", "No account, no QR, nothing to run."))
    out = []
    for index, (title, sub) in enumerate(panels):
        x = 48 + index * 380
        out.append(box(x, 48, 344, 284))
        out.append(f'<circle cx="{x + 44}" cy="268" r="16" fill="{TILE}" stroke="{TEAL}" stroke-width="2"/>')
        out.append(text(x + 44, 274, index + 1, 17, TEAL, 700, anchor="middle"))
        out.append(text(x + 72, 276, title, 24, TEXT, 700))
        out.append(text(x + 28, 310, sub, 17, SUB))
        if index < 2:
            out.append(line([(x + 352, 190), (x + 372, 190)]) + arrow_head(x + 374, 190))
    # 1: the app's icon
    out.append(f'<rect x="166" y="90" width="108" height="108" rx="25" fill="{PAGE}" stroke="{LINE}" stroke-width="2"/>')
    out.append(bird(175, 99, 90, stroke=14))
    # 2: a page to read and its button
    out.append(box(500, 76, 200, 144, fill=PAGE, radius=16))
    for y, end in ((104, 676), (124, 660), (144, 620)):
        out.append(line([(524, y), (end, y)], LINE, 6))
    out.append(f'<rect x="520" y="168" width="160" height="36" rx="12" fill="{TEAL}"/>')
    out.append(text(600, 192, "Accept", 17, PAGE, 700, anchor="middle"))
    # 3: the home screen's shield
    out.append(f'<path d="M980 80 L1022 95 V134 C1022 158 1003 170 980 181 C957 170 938 158 938 134 V95 Z" fill="{TEAL}"/>')
    out.append(line([(962, 130), (975, 144), (999, 113)], PAGE, 8))
    out.append(text(980, 216, "Alerts on", 22, TEXT, 700, anchor="middle"))
    return svg(1200, 380, "".join(out),
               "Install the app from the App Store, accept what the Canarito server keeps, and your alerts are on")


def warning(t):
    alert_s, wave_kms, scale_x, left = 18.8, 3.5, 8.6, 160
    out = [text(48, 56, t["warn_top"], 18, SUB)]
    for second in range(0, 91, 15):
        x = left + second * scale_x
        out.append(f'<line x1="{x}" y1="140" x2="{x}" y2="470" stroke="{LINE}" stroke-width="1"/>')
        out.append(text(x, 496, f"{second} s", 15, SUB, anchor="middle"))
    for row, km in enumerate((20, 50, 100, 200, 300)):
        y = 170 + row * 64
        shaking = km / wave_kms
        early = shaking > alert_s
        end = left + shaking * scale_x
        out.append(text(left - 20, y + 6, f"{km} km", 19, TEXT, 700, anchor="end"))
        out.append(f'<rect x="{left}" y="{y - 7}" width="{end - left}" height="14" rx="4" fill="{LINE}"/>')
        out.append(f'<circle cx="{end}" cy="{y}" r="8" fill="{TEAL if early else CORAL}" stroke="{PAGE}" stroke-width="2"/>')
        gap = f"{abs(shaking - alert_s):.0f}"
        label = t["early"].format(gap) if early else t["late"].format(gap)
        label_x = max(end, left + alert_s * scale_x) + 18
        out.append(text(label_x, y + 6, label, 17, TEAL if early else CORAL, 700))
    x = left + alert_s * scale_x
    out.append(f'<line x1="{x}" y1="128" x2="{x}" y2="470" stroke="{CANARY}" stroke-width="3" stroke-linecap="round"/>')
    out.append(bird(x - 20, 108, 26, stroke=14))
    out.append(text(x + 14, 128, t["alert"], 16, CANARY, 700))
    out.append(text(48, 540, t["warn_bottom"], 18, SUB))
    return svg(1200, 570, "".join(out), t["warn_alt"])


if __name__ == "__main__":
    # The README uses docs/*.svg in English; the site uses both languages.
    site = HERE.parent / "site/public/img"
    site.mkdir(parents=True, exist_ok=True)
    (HERE / "canarito-banner.svg").write_text(banner())
    (HERE / "install.svg").write_text(install())
    for name, draw in (("mesh", mesh), ("connect", connect), ("warning", warning)):
        (HERE / f"{name}.svg").write_text(draw(STRINGS["en"]))
        for language, strings in STRINGS.items():
            (site / f"{name}-{language}.svg").write_text(draw(strings))
    # Link previews must be PNG; render these two with a browser at 1200x630 into site/public/og*.png.
    (site / "og-es.svg").write_text(link_preview("Avisos de sismo en cualquier dispositivo."))
    (site / "og-en.svg").write_text(link_preview("Earthquake warnings on any device."))
