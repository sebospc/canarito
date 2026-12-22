#!/usr/bin/env python3
"""Writes canarito.app in Spanish (/) and English (/en/): python3 site/build.py [--draft]

It refuses to write while a page still holds a {PLACEHOLDER} to fill at launch. --draft writes anyway.
{EFFECTIVE_DATE} is `policyStart` in the app's SharedServer.swift: filled in there, it is filled in here."""
import re
import sys
from datetime import date
from html import escape
from pathlib import Path

PUBLIC = Path(__file__).resolve().parent / "public"
SHARED_SERVER = Path(__file__).resolve().parent.parent / "ios/CanaritoCore/Sources/CanaritoCore/SharedServer.swift"
REPO = "https://github.com/sebospc/canarito"
APP_STORE = "https://apps.apple.com/app/canarito/id6821447675"

PAGES = {
    "es": {
        "path": "index.html", "home": "/", "other": "/en/", "other_label": "English", "other_lang": "en",
        "title": "Canarito: avisos de sismo en cualquier dispositivo",
        "description": "Instala la app en tu iPhone, acepta y recibe los avisos de sismo de Android. Para otros aparatos, Canarito también corre en tu computador. Gratis y de código abierto.",
        "og": "/og.png", "locale": "es_CO",
        "h1": "Los avisos de sismo de Android, en cualquier dispositivo.",
        "lead": "La app ya tiene su propio servidor: instálala en tu iPhone, acepta y funciona. Para cualquier otro aparato, Canarito también corre en tu computador. Gratis y de código abierto.",
        "button": "Ver en GitHub", "store": "Instalar en el iPhone",
        "caveat": 'No es oficial y puede fallar. Solo avisa donde Google envía avisos de sismo: <a href="https://support.google.com/android/answer/9319337?hl=es">su lista</a> no incluye México, Japón, Canadá ni Indonesia, entre otros. <a href="#fallas">Lee qué puede fallar</a>.',
        "phone_alt": "iPhone bloqueado con la notificación de la app de Canarito: Alerta de sismo",
        "laptop_alt": "Computador con la notificación de ntfy en el navegador: Alerta de sismo",
        "lamp": "La luz de la sala, por Home Assistant",
        "now": "ahora", "alert_title": "Alerta de sismo", "alert_body": "Sismo M4.5 cerca de tu zona. Protégete ahora.",
        "alts": ("Sismo, Google, el servidor de Canarito y la app del iPhone; o receptores en tu computador, ntfy y cualquier aparato suscrito",
                 "Instala ntfy, suscríbete a tu enlace y el próximo aviso llega a ese aparato",
                 "Tiempo de aviso por distancia: nada a 20 y 50 km, unos 10 s a 100 km, 38 s a 200 km, 67 s a 300 km"),
        "how_h": "Cómo funciona",
        "how_p": "Google decide quién recibe un aviso según la ubicación que reporta cada aparato. Hay dos formas de aprovecharlo, y la app del iPhone funciona con las dos.",
        "how_1": "El servidor de Canarito es el que usa la app apenas la instalas. Se conecta al servicio de notificaciones de Google como lo hace un celular, sin ningún Android, y escucha las zonas donde están sus iPhone. Solo envía avisos a la app.",
        "how_2": "Tu propio servidor es opcional: un receptor, que es un emulador de Android en tu computador, recibe el aviso y lo manda a tu iPhone y a todo lo que lea un enlace de ntfy. En septiembre de 2026, dos sismos en Colombia llegaron a nuestros emuladores. Los que estaban dentro del radio del aviso lo recibieron; los que estaban a 478 km, no.",
        "connect_h": "Conecta lo que quieras",
        "connect_p": "Tu servidor manda cada aviso a un enlace privado de ntfy, un servicio gratis. Todo lo que se suscriba a ese enlace lo recibe. El servidor de Canarito no usa ntfy.",
        "connect_1": 'En el celular y el computador, usa la app ntfy en <a href="https://apps.apple.com/app/ntfy/id1625396347">iPhone</a> y <a href="https://play.google.com/store/apps/details?id=io.heckel.ntfy">Android</a>, o <a href="https://ntfy.sh/app">ntfy.sh/app</a> en cualquier navegador.',
        "connect_2": "Para algo más fuerte, usa una sirena, un parlante o una luz con Home Assistant, o tu propio script. En iPhone, ni Canarito ni ntfy suenan en modo silencio: Apple guarda eso para las apps con un permiso especial.",
        "follow_h": "Te sigue cuando viajas",
        "follow_p": "La app envía tu posición redondeada a 1 km, al empezar y cuando te mueves más de 1 km, y el aviso es para la zona donde estás. Para eso necesita tu ubicación «Siempre». Tu posición exacta no sale del iPhone.",
        "follow_1": "En el servidor de Canarito no hay nada que configurar. Cuando llegas a otra zona, el servidor empieza a escucharla, si Google envía avisos allí. Mientras tanto la app puede decir que los avisos pueden no llegar.",
        "follow_2": "En tu propio servidor, un receptor sigue a cada persona que viaja, con la app de Canarito o con OwnTracks si no tiene iPhone. Al llegar a casa su receptor se duerme y el de la casa le avisa también. Cada receptor usa unos 3,4 GB de memoria, medidos: un computador de 16 GB alcanza para la casa y dos personas fuera al tiempo.",
        "warn_h": "Cuánto aviso tienes",
        "warn_p": "Depende de qué tan lejos estés del epicentro. Google dice que solo el 36% de sus propios usuarios recibe el aviso antes del temblor.",
        "risks_h": "Qué puede fallar",
        "risks_p": "Léelo antes de confiar en Canarito para algo importante.",
        "risks": (
            ("Países que Google no lista", "Canarito solo recibe lo que Google envía, y Google no envía avisos de sismo en todos los países. Su lista no incluye México, Japón, Canadá, Indonesia, China, Corea del Sur ni Taiwán, entre otros. Allí Canarito no te avisará, con ningún servidor, y la app no te da por cubierto. A 1,5 km o menos de la frontera con uno de esos países, de los dos lados, la app tampoco te da por cubierto, aunque un aviso que llegue sí te llega."),
            ("Los términos de Google", "Google no permite redistribuir sus datos sin permiso, y Canarito no lo tiene. Si montas tu propio servidor, además, la licencia del emulador es solo para desarrollar apps. Esa parte es decisión tuya."),
            ("Google lo puede apagar", "Nada de esto es un canal oficial. Google no documenta el servicio al que se conecta el servidor de Canarito, y su sistema contra abusos lee los sensores del emulador. En nuestras pruebas no bloqueó los avisos, y si eso cambia Google no te va a avisar."),
        ),
        "shared_risks_h": "Con el servidor de Canarito",
        "shared_risks": (
            ("Un canal en silencio", "Si Google dejara de enviar, se vería igual que un día sin sismos. Cada 30 minutos el servidor busca en los catálogos públicos un sismo que debía llegar a uno de sus teléfonos y no llegó. Cada 3 horas prueba la conexión, si hay una alerta en curso que sirva de referencia. Si algo falla, la app dice «Los avisos pueden no llegar». Hasta entonces no lo sabrías."),
            ("Un solo servidor para todos", "Si se cae, ningún iPhone conectado a él recibe avisos. La app te lo dice cuando la abres, y te avisa por su cuenta después de unas 30 horas sin saber del servidor."),
            ("La ubicación", "Sin tu ubicación no te puedes unir. Si la dejas en «Al usar la app», el servidor se queda con la zona donde abriste la app por última vez."),
            ("El modo silencio", "Con el iPhone en silencio, el aviso no suena. Apple solo lo permite con un permiso especial, y Canarito no lo tiene."),
            ("Sin espacio", "El servidor recibe un número limitado de teléfonos, hoy 5.000. Si está lleno, la app te lo dice y puedes usar un servidor propio."),
        ),
        "own_risks_h": "Con tu propio servidor",
        "own_risks_p": "Canarito te avisa por un enlace aparte cuando algo falla, y cuando hubo un sismo cerca que no le llegó.",
        "own_risks": (
            ("Ubicación vieja", "Un emulador con una ubicación de unas 25 horas se perdió un aviso. Canarito lo reinicia cada 18 horas, y cada reinicio deja unos 10 minutos sin cobertura."),
            ("El servicio de Google nunca arranca", "Uno de cada ocho emuladores nuevos nunca se registró. A los 90 minutos Canarito te avisa por el enlace de administración y reinicia el emulador cada 90 minutos hasta que se registre. Si nunca lo hace, créalo de nuevo."),
            ("Un receptor que sigue llega tarde", "Se mueve como mucho cada 5 minutos y Google tarda unos minutos más, así que los primeros minutos después de un viaje largo pueden quedar sin cobertura. Si OwnTracks deja de enviar, se queda en el último lugar conocido; a las 6 horas sin posición te llega un aviso por el enlace de administración."),
            ("Un país sin avisos de Google", "Un receptor ahí funciona pero no recibe avisos. setup, el enlace de administración y el mensaje de la mañana te lo dicen. Cerca de una frontera dicen que no se sabe."),
            ("Duplicados", "Un reintento puede mandar el mismo aviso dos veces. Preferimos dos veces a ninguna."),
            ("Enlaces públicos", "Quien conozca el nombre de un tema en ntfy.sh lo puede leer. Canarito inventa un nombre al azar: no lo compartas fuera de tu familia."),
            ("El computador dormido", "Si el computador se suspende, el receptor se detiene. Al despertar, Canarito te dice cuánto tiempo estuvo sin cobertura. Desactiva la suspensión en ese equipo."),
        ),
        "start_h": "Empieza",
        "start_p": "Necesitas un iPhone con iOS 26 o posterior. No hay cuentas ni nada que configurar.",
        "start_1": "Instala la app, ábrela, toca Continuar y permite las notificaciones y la ubicación «Siempre». Lee qué guarda el servidor de Canarito y toca Aceptar. Los primeros minutos la app puede decir que los avisos pueden no llegar, mientras el servidor empieza a escuchar tu zona. En un país que Google no lista lo seguirá diciendo, porque ahí no llegan avisos. A 1,5 km o menos de su frontera también lo dice, aunque un aviso que llegue sí te llega.",
        "start_2": 'En Ajustes, «Enviar aviso de prueba» te deja oír cómo suena. «Salir de este servidor» borra tu iPhone del servidor. La <a href="/privacy/">página de privacidad</a> dice qué se guarda y quién responde por ello.',
        "own_h": "Tu propio servidor",
        "own_p": "Es opcional. Sirve para avisar a algo que no sea un iPhone, o si prefieres no depender del servidor de Canarito. Necesitas macOS o Linux, Python 3.9 o posterior y las herramientas de línea de comandos de Android.",
        "costs_h": "Cuánto cuesta",
        "costs_p": "La app de Canarito ya tiene su propio servidor, y es gratis. Esto es lo que necesitas si prefieres montar el tuyo. La nube es el servidor de AWS que usamos en octubre de 2026.",
        "costs_ways": ("Servidor de Canarito", "Tu computador", "Un servidor en la nube"),
        "costs": (
            ("Dinero al mes", "Gratis", "Tu electricidad, que no hemos medido. ntfy tiene un servicio gratis y a Apple no le pagas nada.", "Unos US$30. El nuestro costó cerca de US$1 al día, con disco e IP pública."),
            ("Memoria RAM", "Nada tuyo", "Unos 3,4 GB por receptor, medidos.", "16 GB"),
            ("Cuánto cabe", "Hoy, 5.000 teléfonos", "Con 8 GB, solo la casa. Con 16 GB, la casa y dos personas fuera al tiempo.", "La casa y dos personas fuera al tiempo."),
            ("Procesador", "Nada tuyo", "No lo hemos medido.", "2 vCPU. Quedaron cortas unos diez minutos al arrancar tres receptores a la vez."),
            ("Disco", "Nada tuyo", "Unos GB para descargar Android. El total no lo hemos medido.", "Incluido en el precio."),
            ("Primer arranque", "Unos minutos", "Unos 2 minutos, y de 15 a 60 más hasta que arranca el servicio de sismos de Google.", "Tres receptores listos en menos de 20 minutos."),
            ("Quién lo mantiene", "Canarito", "Tú. El computador tiene que quedarse encendido.", "Tú. AWS puede apagar un servidor de este tipo, y mientras tanto no hay cobertura."),
        ),
        "comments": ("# donde esté el tuyo", "# tu lugar, desde cualquier mapa", "# déjalo corriendo"),
        "after": "La primera vez, el servicio de sismos de Google tarda de 15 a 60 minutos en arrancar dentro del emulador. Espera la línea <code>AEA registered</code>. Para vincular tu iPhone, tu servidor necesita primero una dirección HTTPS (<code>canarito.py serve</code>). Luego, en la app, toca «Usar mi propio servidor» y escanea el QR de <code>canarito.py pair</code>. Las instrucciones completas están en GitHub.",
        "footer_left": "Canarito · código abierto, licencia MIT",
        "footer_right": "No está afiliado a Google. Android Earthquake Alerts es un servicio de Google.",
    },
    "en": {
        "path": "en/index.html", "home": "/en/", "other": "/", "other_label": "Español", "other_lang": "es",
        "title": "Canarito: earthquake early warnings on any device",
        "description": "Install the app on your iPhone, accept, and get Android's earthquake early warnings. For other devices, Canarito also runs on your computer. Free and open source.",
        "og": "/og-en.png", "locale": "en_US",
        "h1": "Android's earthquake warnings, on any device.",
        "lead": "The app now has its own server: install it on your iPhone, accept, and it works. For any other device, Canarito also runs on your computer. Free and open source.",
        "button": "See it on GitHub", "store": "Install on your iPhone",
        "caveat": 'Not official, and it can fail. It only alerts where Google sends earthquake alerts: <a href="https://support.google.com/android/answer/9319337?hl=en">Google\'s list</a> does not include Mexico, Japan, Canada or Indonesia, among others. <a href="#risks">Read what can go wrong</a>.',
        "phone_alt": "Locked iPhone with a notification from the Canarito app: Earthquake alert",
        "laptop_alt": "Computer with the ntfy notification in the browser: Earthquake alert",
        "lamp": "The living room light, through Home Assistant",
        "now": "now", "alert_title": "Earthquake alert", "alert_body": "Earthquake M4.5 near you. Take cover now.",
        "alts": ("Quake, Google, the Canarito server and the iPhone app; or receptors on your computer, ntfy, and any device that subscribes",
                 "Install ntfy, subscribe to your link, and the next alert arrives on that device",
                 "Warning time by distance: none at 20 and 50 km, about 10 s at 100 km, 38 s at 200 km, 67 s at 300 km"),
        "how_h": "How it works",
        "how_p": "Google picks who gets an alert by the location each device reports. There are two ways to use that, and the iPhone app works with both.",
        "how_1": "The Canarito server is the one the app uses as soon as you install it. It connects to Google's push service the way a phone does, with no Android, and listens to the areas where its iPhones are. It only sends alerts to the app.",
        "how_2": "Your own server is optional: a receptor, which is an Android emulator on your computer, gets the alert and sends it to your iPhone and to anything that reads an ntfy link. In September 2026, two quakes in Colombia reached our emulators. The ones inside the alert radius got the warning; the ones 478 km away did not.",
        "connect_h": "Connect anything",
        "connect_p": "Your server sends every alert to a private link on ntfy, a free service. Anything subscribed to that link gets it. The Canarito server does not use ntfy.",
        "connect_1": 'On a phone or computer, use the ntfy app on <a href="https://apps.apple.com/app/ntfy/id1625396347">iPhone</a> and <a href="https://play.google.com/store/apps/details?id=io.heckel.ntfy">Android</a>, or <a href="https://ntfy.sh/app">ntfy.sh/app</a> in any browser.',
        "connect_2": "For something louder, use a siren, a speaker or a light through Home Assistant, or your own script. On iPhone, neither Canarito nor ntfy rings through silent mode: Apple keeps that for apps with a special permission.",
        "follow_h": "It follows you when you travel",
        "follow_p": "The app sends your position, rounded to 1 km, at the start and when you move more than 1 km, and the alert is for the area where you are. For that it needs your location “Always”. Your exact position never leaves the iPhone.",
        "follow_1": "On the Canarito server there is nothing to set up. When you get to another area, the server starts listening to it, if Google sends alerts there. Until it does, the app can say that alerts may not arrive.",
        "follow_2": "On your own server, one receptor follows each person who travels, with the Canarito app, or with OwnTracks for someone with no iPhone. When they get home, their receptor sleeps and the home receptor alerts them too. Each receptor uses about 3.4 GB of memory, measured: a 16 GB computer fits home and two people away at the same time.",
        "warn_h": "How much warning you get",
        "warn_p": "It depends on how far you are from the epicenter. Google says only 36% of its own users get the alert before the shaking.",
        "risks_h": "What can go wrong",
        "risks_p": "Read this before you trust Canarito with anything important.",
        "risks": (
            ("Countries Google does not list", "Canarito only gets what Google sends, and Google does not send earthquake alerts in every country. Its list does not include Mexico, Japan, Canada, Indonesia, China, South Korea or Taiwan, among others. There Canarito cannot alert you, on either server, and the app does not show you as covered. Within 1.5 km of a border with one of them, on both sides, the app does not show you as covered either, though an alert that comes still reaches you."),
            ("Google's terms", "Google does not allow passing its data on without permission, and Canarito has none. If you run your own server, the emulator license also covers app development only. That part is your decision."),
            ("Google can stop it", "None of this is an official feed. Google does not document the service the Canarito server connects to, and its anti-abuse system reads the emulator's sensors. It did not block alerts in our tests, and Google will not tell you if that changes."),
        ),
        "shared_risks_h": "With the Canarito server",
        "shared_risks": (
            ("A silent channel", "If Google stopped sending, it would look the same as a day with no quakes. Every 30 minutes the server looks in the public catalogs for a quake that should have reached one of its phones and did not. Every 3 hours it tests the connection, if there is a running alert to test it with. If something fails, the app says \"Alerts may not arrive\". Until then you would not know."),
            ("One server for everyone", "If it stops, no iPhone connected to it gets alerts. The app says so when you open it, and warns you by itself after about 30 hours with no news from the server."),
            ("Location", "Without your location you cannot join. If you leave it on \"While Using the App\", the server stays with the area where you last opened the app."),
            ("Silent mode", "With the iPhone in silent mode, the alert does not sound. Apple allows that only with a special permission, and Canarito does not have it."),
            ("No room", "The server takes a limited number of phones, 5,000 today. If it is full, the app tells you and you can use a server of your own."),
        ),
        "own_risks_h": "With your own server",
        "own_risks_p": "Canarito tells you on a separate link when something breaks, and when a nearby quake reached no alert.",
        "own_risks": (
            ("Old location", "An emulator with a location about 25 hours old missed an alert. Canarito reboots it every 18 hours, and each reboot leaves about 10 minutes without coverage."),
            ("Google's service never starts", "One in eight new emulators never registered. After 90 minutes Canarito tells you on the admin link and restarts the emulator every 90 minutes until it registers. If it never does, create it again."),
            ("A following receptor trails", "It moves at most every 5 minutes and Google takes a few minutes more, so the first minutes after a long trip can be uncovered. If OwnTracks stops sending, it stays at the last known place; after 6 hours without a position the admin link tells you."),
            ("A country without Google's alerts", "A receptor there works but gets no alerts. setup, the admin link and the morning message say so. Next to a border they say it is not known."),
            ("Duplicates", "A retry can send the same alert twice. We chose twice over never."),
            ("Public links", "Anyone who knows an ntfy.sh topic name can read it. Canarito picks a random name: keep it within your family."),
            ("A sleeping computer", "If the computer suspends, the receptor stops. When it wakes, Canarito tells you how long it had no coverage. Turn off sleep on that machine."),
        ),
        "start_h": "Start",
        "start_p": "You need an iPhone with iOS 26 or later. There are no accounts and nothing to set up.",
        "start_1": "Install the app, open it, tap Continue, and allow notifications and location “Always”. Read what the Canarito server keeps and tap Accept. For the first few minutes the app can say that alerts may not arrive, while the server starts listening to your area. In a country Google does not list it keeps saying so, because no alerts come there. Within 1.5 km of its border it says so too, though an alert that comes still reaches you.",
        "start_2": 'In Settings, "Send a test alert" lets you hear it. "Leave this server" deletes your iPhone from the server. The <a href="/en/privacy/">privacy page</a> says what is kept and who answers for it.',
        "own_h": "Your own server",
        "own_p": "It is optional. Use it to alert something that is not an iPhone, or if you would rather not depend on the Canarito server. You need macOS or Linux, Python 3.9 or newer, and the Android command line tools.",
        "costs_h": "What it costs",
        "costs_p": "The Canarito app now has its own server, and it is free. This is what you need if you would rather run your own. The cloud one is the AWS server we used in October 2026.",
        "costs_ways": ("Canarito server", "Your computer", "A cloud server"),
        "costs": (
            ("Money per month", "Free", "Your electricity, which we have not measured. ntfy has a free service, and you pay Apple nothing.", "About US$30. Ours cost about US$1 a day, with disk and public IP."),
            ("RAM", "None of yours", "About 3.4 GB per receptor, measured.", "16 GB"),
            ("What fits", "5,000 phones today", "With 8 GB, home only. With 16 GB, home and two people away at the same time.", "Home and two people away at the same time."),
            ("Processor", "None of yours", "We have not measured it.", "2 vCPU. They fell short for about ten minutes while three receptors started at once."),
            ("Disk", "None of yours", "A few GB to download Android. We have not measured the total.", "Included in the price."),
            ("First start", "A few minutes", "About 2 minutes, and 15 to 60 more until Google's earthquake service starts.", "Three receptors ready within 20 minutes."),
            ("Who keeps it running", "Canarito", "You. The computer has to stay on.", "You. AWS can stop a server of this kind, and there is no coverage until it is back."),
        ),
        "comments": ("# where yours is", "# your place, from any map", "# leave it running"),
        "after": "The first time, Google's earthquake service takes 15 to 60 minutes to start inside the emulator. Wait for the line <code>AEA registered</code>. To link your iPhone, your server first needs an HTTPS address (<code>canarito.py serve</code>). Then tap \"Use my own server\" in the app and scan the QR from <code>canarito.py pair</code>. Full instructions are on GitHub.",
        "footer_left": "Canarito · open source, MIT license",
        "footer_right": "Not affiliated with Google. Android Earthquake Alerts is a Google service.",
    },
}

BIRD = "M8 64 C27 72 33 40 57 33 C70 29 79 34 84 41 L95 44 L84 49 C80 65 63 75 40 73"
BULB = "M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2V16h5v-.1c0-.8.4-1.5 1-2A6 6 0 0 0 12 3z"


FOOTER_LINKS = {"es": (("support/", "Ayuda"), ("privacy/", "Privacidad")),
                "en": (("support/", "Support"), ("privacy/", "Privacy"))}
# On the help and privacy pages these become links; the text around them stays escaped.
DOC_LINKS = {"support@canarito.app": "mailto:support@canarito.app", "github.com/sebospc/canarito": f"{REPO}/issues",
             "la lista de países": "/#fallas", "the list of countries": "/en/#risks"}


def footer(lang, t):
    """Every page links the help and privacy pages, except the one it is."""
    here = "/" + t["path"].removesuffix("index.html")
    links = "".join(f' · <a href="{t["home"]}{slug}">{label}</a>'
                    for slug, label in FOOTER_LINKS[lang] if t["home"] + slug != here)
    return f'<footer><span>{escape(t["footer_left"])}{links}</span><span>{escape(t["footer_right"])}</span></footer>'


def figure(name, lang, alt):
    """The wide drawing, and up to 860 px its phone drawing. Sizes come from the SVGs that docs/images.py wrote."""
    def size(file):
        return re.search(r'width="(\d+)" height="(\d+)"', (PUBLIC / "img" / file).read_text()).groups()
    wide, phone = f"/img/{name}-{lang}.svg", f"/img/{name}-phone-{lang}.svg"
    (wide_width, wide_height), (phone_width, phone_height) = size(wide[5:]), size(phone[5:])
    return (f'<div class="figwrap"><picture><source media="(max-width:860px)" srcset="{phone}" width="{phone_width}" '
            f'height="{phone_height}"><img class="figure" src="{wide}" alt="{alt}" width="{wide_width}" '
            f'height="{wide_height}"></picture></div>')


def costs_table(ways, rows):
    """On a phone the CSS stacks the cells, so each one carries its column's name, and the roles keep it a table."""
    head = "".join(f'<th role="columnheader" scope="col">{escape(way)}</th>' for way in ways)
    body = "".join(
        f'<tr role="row"><th role="rowheader" scope="row">{escape(name)}</th>'
        + "".join(f'<td role="cell" data-way="{escape(way)}">{escape(cell)}</td>' for way, cell in zip(ways, cells))
        + "</tr>" for name, *cells in rows)
    return (f'<table class="costs" role="table"><thead role="rowgroup"><tr role="row"><td role="cell"></td>{head}</tr></thead>'
            f'<tbody role="rowgroup">{body}</tbody></table>')


def page(lang, t):
    risks_id = "fallas" if lang == "es" else "risks"
    risks, shared_risks, own_risks = (
        "".join(f'<div class="risk"><b>{escape(name)}</b><p>{escape(text)}</p></div>' for name, text in t[group])
        for group in ("risks", "shared_risks", "own_risks"))
    sdk, setup, run = t["comments"]
    alert_title, alert_body = escape(t["alert_title"]), escape(t["alert_body"])
    store_button = f'<a class="button" href="{APP_STORE}">{escape(t["store"])}</a>'
    code_button = f'<a class="button plain" href="{REPO}">{escape(t["button"])}</a>'
    mesh_alt, connect_alt, warning_alt = (escape(alt) for alt in t["alts"])
    return f'''<!doctype html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(t["title"])}</title>
<meta name="description" content="{escape(t["description"])}">
<meta name="referrer" content="no-referrer">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="alternate" hreflang="{t["other_lang"]}" href="https://canarito.app{t["other"]}">
<meta property="og:type" content="website">
<meta property="og:url" content="https://canarito.app{t["home"]}">
<meta property="og:title" content="{escape(t["title"])}">
<meta property="og:description" content="{escape(t["description"])}">
<meta property="og:image" content="https://canarito.app{t["og"]}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:locale" content="{t["locale"]}">
<meta name="twitter:card" content="summary_large_image">
<link rel="stylesheet" href="/styles.css">
</head>
<body>
<div class="wrap">
<header>
  <a class="brand" href="{t["home"]}" aria-label="Canarito"><svg viewBox="0 0 100 100" aria-hidden="true"><path d="{BIRD}" fill="none" stroke="currentColor" stroke-width="10" stroke-linecap="round" stroke-linejoin="round"/></svg><span class="wm">Canarito</span></a>
  <a class="lang" href="{t["other"]}" hreflang="{t["other_lang"]}" lang="{t["other_lang"]}">{t["other_label"]}</a>
</header>
<main>
<div class="hero">
  <h1>{escape(t["h1"])}</h1>
  <p class="lead">{escape(t["lead"])}</p>
  <div class="actions">{store_button}{code_button}<p class="caveat">{t["caveat"]}</p></div>
  <div class="trio">
    <div class="phone" role="img" aria-label="{escape(t["phone_alt"])}"><div class="screen"><div class="island"></div>
      <p class="clock">10:24</p>
      <div class="notif"><span class="app"><svg viewBox="0 0 100 100" aria-hidden="true"><path d="{BIRD}" fill="none" stroke="currentColor" stroke-width="14" stroke-linecap="round" stroke-linejoin="round"/></svg></span><div><b>{alert_title}</b>{alert_body}</div></div>
    </div></div>
    <div class="laptop" role="img" aria-label="{escape(t["laptop_alt"])}"><div class="lid"><div class="web"><div class="bar"></div>
      <div class="toast"><b>{alert_title}</b>{alert_body}<br><span>ntfy.sh · {t["now"]}</span></div></div></div><div class="base"></div></div>
    <div class="lamp"><div class="glow"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="{BULB}" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg></div>{escape(t["lamp"])}</div>
  </div>
</div>

<section>
  <h2>{escape(t["how_h"])}</h2>
  <p>{escape(t["how_p"])}</p>
  {figure("mesh", lang, mesh_alt)}
  <div class="notes"><p>{t["how_1"]}</p><p>{t["how_2"]}</p></div>
</section>

<section>
  <h2>{escape(t["start_h"])}</h2>
  <p>{escape(t["start_p"])}</p>
  <div class="notes"><p>{t["start_1"]}</p><p>{t["start_2"]}</p></div>
  <div class="actions">{store_button}</div>
</section>

<section>
  <h2>{escape(t["follow_h"])}</h2>
  <p>{escape(t["follow_p"])}</p>
  <div class="notes"><p>{t["follow_1"]}</p><p>{t["follow_2"]}</p></div>
</section>

<section>
  <h2>{escape(t["warn_h"])}</h2>
  <p>{escape(t["warn_p"])}</p>
  {figure("warning", lang, warning_alt)}
</section>

<section id="{risks_id}">
  <h2>{escape(t["risks_h"])}</h2>
  <p>{escape(t["risks_p"])}</p>
  <div class="risks">{risks}</div>
  <h3>{escape(t["shared_risks_h"])}</h3>
  <div class="risks">{shared_risks}</div>
  <h3>{escape(t["own_risks_h"])}</h3>
  <p class="after">{escape(t["own_risks_p"])}</p>
  <div class="risks">{own_risks}</div>
</section>

<section>
  <h2>{escape(t["own_h"])}</h2>
  <p>{escape(t["own_p"])}</p>
  <h3>{escape(t["costs_h"])}</h3>
  <p class="after">{escape(t["costs_p"])}</p>
  {costs_table(t["costs_ways"], t["costs"])}
<pre><code>git clone {REPO}.git && cd canarito
export ANDROID_HOME=/opt/homebrew/share/android-commandlinetools   <span class="c">{escape(sdk)}</span>
python3 canarito.py setup --name home --lat 4.711 --lon -74.072   <span class="c">{escape(setup)}</span>
python3 canarito.py run --name home                               <span class="c">{escape(run)}</span></code></pre>
  <p class="after">{t["after"]}</p>
  <div class="actions">{code_button}</div>
</section>

<section>
  <h2>{escape(t["connect_h"])}</h2>
  <p>{escape(t["connect_p"])}</p>
  {figure("connect", lang, connect_alt)}
  <div class="notes"><p>{t["connect_1"]}</p><p>{t["connect_2"]}</p></div>
</section>
</main>
{footer(lang, t)}
</div>
</body>
</html>
'''


PRIVACY = {
    "es": {
        "path": "privacy/index.html", "home": "/", "other": "/en/privacy/", "other_label": "English", "other_lang": "en", "locale": "es_CO",
        "title": "Privacidad de Canarito", "description": "Qué envía la app de Canarito, a quién, qué se guarda y quién responde por ello.",
        "h1": "Privacidad de la app de Canarito", "updated": "Última actualización: 14 de diciembre de 2026.",
        "intro": "Canarito es gratis y de código abierto, sin cuentas ni correo. La app usa el servidor de Canarito, que funciona apenas la instalas, o un servidor propio que vinculas con un QR. Esta página dice qué envía la app, a quién, qué se guarda y quién responde por ello. Para el servidor de Canarito es también su política de tratamiento de datos personales (Ley 1581 de 2012).",
        "sections": (
            ("Quién es responsable", (
                "Del servidor de Canarito: Sebastian Ospina, persona natural, con domicilio y dirección en Medellín, Colombia. Correo support@canarito.app, teléfono +57 3225862723. Esa misma persona atiende las consultas y los reclamos.",
                "De un servidor propio: quien lo administra es responsable de lo que ese servidor guarda y por cuánto tiempo. Pregúntale. Puede ver tu posición redondeada, el nombre del dispositivo y el identificador de push. Esta política no cubre ese servidor.",
            )),
            ("Lo que envía la app", (
                "Al servidor de Canarito: tu posición redondeada a dos decimales (unos 1 km), al empezar y cuando te mueves más de 1 km, y un identificador de push de tu iPhone, sellado para que solo el relé de Canarito lo pueda abrir.",
                "A un servidor propio, el que vinculaste con el QR: lo mismo, una vez al vincular y cuando te mueves más de 1 km, más un nombre para el dispositivo, el genérico que iOS da a las apps.",
                "Al relé de Canarito, al empezar y cada vez que Apple cambia el token de tu iPhone: ese token, para recibir el identificador sellado.",
                "Cada envío lleva también la versión de la app y la del sistema, que el iPhone añade por su cuenta.",
            )),
            ("Lo que guarda el servidor de Canarito y para qué", (
                "Por cada teléfono guarda el identificador de push sellado, la posición redondeada y una huella (hash) de la clave del dispositivo. No guarda tu nombre, tu correo, tu teléfono ni tu dirección IP. La IP solo se usa en memoria, durante una hora, para limitar cuántos teléfonos se registran desde una misma dirección. Para no contar dos veces un teléfono que responde al aviso silencioso diario, su identificador queda un rato en memoria; no se guarda ni se escribe en los registros.",
                "Se usan para enviarte las alertas de sismo de tu zona, los avisos de prueba que pides y un aviso silencioso diario que comprueba que el servidor sigue contigo. Para saber si funciona, el servidor también cuenta cuántos teléfonos se unen con cada versión de la app y cuántos responden a ese aviso diario, sin registrar cuáles son ni guardar nada más de cada uno. Con las posiciones, el servidor decide qué zonas escuchar; una zona cubre un área amplia y no dice quién está en ella. Tus datos no se venden ni se usan para nada más.",
                "Se guardan hasta que sales del servidor o hasta que Apple dice que el token de tu iPhone ya no sirve. La base de datos existe mientras el servidor de Canarito funcione.",
            )),
            ("Quién más trata tus datos", (
                "El servidor de Canarito y el relé corren en Amazon Web Services, en Estados Unidos (us-east-1). Amazon trata los datos solo por cuenta del responsable, como encargado.",
                "Lo que la app les envía pasa antes por Cloudflare, también encargado, que lo recibe en su red, en varios países, y lo reenvía a Amazon. Mientras pasa, Cloudflare ve tu dirección IP y el contenido. Canarito no guarda nada allí y tiene apagados los registros de ese reenvío. Cloudflare puede conservar datos del tráfico, como la IP, según su propia política.",
                "El aviso va del servidor al relé, del relé a Apple y de Apple a tu iPhone. El relé es de código abierto (carpeta relay del repositorio). No guarda tokens, vinculaciones ni avisos, y sus registros solo tienen códigos de estado e identificadores de servidor. Apple procesa los avisos según sus propias políticas.",
            )),
            ("Tus derechos", (
                "Puedes conocer, actualizar y corregir tus datos, pedir prueba de que autorizaste su uso, saber cómo se han usado, revocar la autorización, pedir que se borren y quejarte ante la Superintendencia de Industria y Comercio (SIC). Consultar tus datos es gratis.",
            )),
            ("Cómo ejercerlos", (
                "En el servidor de Canarito, «Salir de este servidor», en Ajustes de la app, borra tu teléfono del servidor y revoca la autorización. En un servidor propio, «Desvincular este iPhone» pide al servidor que borre el dispositivo; si no responde, quien lo administra puede quitarlo. Borrar la app quita lo que está en el iPhone.",
                "Para cualquier otra solicitud sobre el servidor de Canarito, escribe a support@canarito.app o llama al +57 3225862723. Como el servidor no guarda tu nombre, el responsable te dirá cómo reconocer tu teléfono. Las consultas se responden en máximo 10 días hábiles y los reclamos en máximo 15. Después de pedirlo al responsable, puedes quejarte ante la SIC.",
            )),
            ("Lo que no envía", (
                "Tu posición exacta no sale del iPhone. La app no tiene cuentas, anuncios, análisis ni rastreo, y no usa SDK de terceros. La cámara solo lee el QR para vincular, y no guarda nada.",
            )),
            ("Lo que se queda en tu iPhone", (
                "El servidor que usas y, si lo vinculaste con un QR, el nombre de tu receptor; la clave del dispositivo (en el llavero de iOS), la última posición enviada y los identificadores de los últimos 50 avisos, para que un mismo aviso no suene dos veces.",
                "Tus respuestas a la política del servidor de Canarito: cuándo la aceptaste o retiraste el permiso, y la fecha de la política en cada caso. Son la prueba de tu autorización. Canarito no las envía a ningún servidor, y siguen en el iPhone aunque salgas del servidor.",
            )),
            ("Vigencia y cambios", (
                "Esta política rige desde el {EFFECTIVE_DATE}. Un cambio importante se avisa en la app antes de aplicarlo. Los cambios a esta página quedan en el historial del repositorio. Las preguntas sobre la app van a los issues de github.com/sebospc/canarito.",
            )),
        ),
        "footer_left": "Canarito · código abierto, licencia MIT", "footer_right": "No es un sistema oficial de alertas.",
    },
    "en": {
        "path": "en/privacy/index.html", "home": "/en/", "other": "/privacy/", "other_label": "Español", "other_lang": "es", "locale": "en_US",
        "title": "Canarito privacy", "description": "What the Canarito app sends, to whom, what is kept, and who answers for it.",
        "h1": "Canarito app privacy", "updated": "Last updated: 14 December 2026.",
        "intro": "Canarito is free and open source, with no accounts and no email. The app uses the Canarito server, which works as soon as you install it, or a server of your own that you link with a QR. This page says what the app sends, to whom, what is kept, and who answers for it. For the Canarito server it is also its personal data policy under Colombian law (Ley 1581 de 2012).",
        "sections": (
            ("Who is responsible", (
                "For the Canarito server: Sebastian Ospina, a natural person, domiciled in Medellín, Colombia, with the address there too. Email support@canarito.app, phone +57 3225862723. The same person answers questions and complaints.",
                "For a server of your own: whoever runs it is responsible for what that server stores and for how long. Ask them. They can see your rounded position, the device name and the push identifier. This policy does not cover that server.",
            )),
            ("What the app sends", (
                "To the Canarito server: your position rounded to two decimals (about 1 km), at the start and when you move more than 1 km, and a push identifier of your iPhone, sealed so only the Canarito relay can open it.",
                "To a server of your own, the one you linked with the QR: the same, once when you link and when you move more than 1 km, plus a name for the device, the generic one iOS gives apps.",
                "To the Canarito relay, at the start and each time Apple changes your iPhone's token: that token, to get the sealed identifier back.",
                "Each message also carries the version of the app and of the system, which the iPhone adds by itself.",
            )),
            ("What the Canarito server keeps, and why", (
                "For each phone it keeps the sealed push identifier, the rounded position and a fingerprint (hash) of the device key. It does not keep your name, email, phone number or IP address. The IP is only used in memory, for one hour, to limit how many phones sign up from one address. So that a phone that answers the silent daily push is not counted twice, its id stays in memory for a while; it is never stored or logged.",
                "They are used to send you earthquake alerts for your area, the test alerts you ask for, and a silent daily push that checks the server is still with you. To know if it works, the server also counts how many phones join with each app version and how many answer that daily push, without recording which ones they are or keeping anything more about each one. From the positions, the server decides which areas to listen to; an area covers a wide region and does not say who is in it. Your data is not sold or used for anything else.",
                "They are kept until you leave the server or until Apple says your iPhone's token no longer works. The database exists as long as the Canarito server runs.",
            )),
            ("Who else handles your data", (
                "The Canarito server and the relay both run on Amazon Web Services, in the United States (us-east-1). Amazon handles the data only on behalf of the responsible person, as a processor (encargado).",
                "What the app sends them goes first through Cloudflare, also a processor, which receives it on its network, in several countries, and forwards it to Amazon. While it passes, Cloudflare sees your IP address and the content. Canarito keeps nothing there and has the logs of that forwarding turned off. Cloudflare may keep traffic data, such as the IP, under its own policy.",
                "The alert goes from the server to the relay, from the relay to Apple, and from Apple to your iPhone. The relay is open source (the relay folder of the repository). It stores no tokens, pairings or alerts, and its logs hold only status codes and server ids. Apple handles alerts under its own policies.",
            )),
            ("Your rights", (
                "You can know, update and correct your data, ask for proof that you allowed its use, learn how it was used, withdraw your permission, ask for it to be deleted, and complain to Colombia's data protection authority, the Superintendencia de Industria y Comercio (SIC). Looking at your data is free.",
            )),
            ("How to use them", (
                "On the Canarito server, \"Leave this server\" in the app's Settings deletes your phone from the server and withdraws your permission. On a server of your own, \"Unlink this iPhone\" asks the server to delete the device; if it does not answer, whoever runs it can remove it. Deleting the app removes what is on the iPhone.",
                "For any other request about the Canarito server, write to support@canarito.app or call +57 3225862723. As the server does not keep your name, you will be told how to point out your phone. Questions are answered within 10 business days and complaints within 15. After asking the responsible person, you can complain to the SIC.",
            )),
            ("What it does not send", (
                "Your exact position never leaves the iPhone. The app has no accounts, ads, analytics or tracking, and uses no third-party SDK. The camera only reads the QR to link, and saves nothing.",
            )),
            ("What stays on your iPhone", (
                "The server you use and, if you linked it with a QR, your receptor's name; the device key (in the iOS Keychain), the last position sent, and the ids of the last 50 alerts, so the same alert does not ring twice.",
                "Your answers to the Canarito server's policy: when you accepted it or withdrew your permission, and the date of the policy each time. They are the proof of your permission. Canarito sends them to no server, and they stay on the iPhone even after you leave the server.",
            )),
            ("Effective date and changes", (
                "This policy applies from {EFFECTIVE_DATE}. An important change is told in the app before it applies. Changes to this page stay in the repository history. Questions about the app go to the issues of github.com/sebospc/canarito.",
            )),
        ),
        "footer_left": "Canarito · open source, MIT license", "footer_right": "Not an official alert system.",
    },
}


SUPPORT = {
    "es": {
        "path": "support/index.html", "home": "/", "other": "/en/support/", "other_label": "English", "other_lang": "en", "locale": "es_CO",
        "title": "Ayuda de Canarito", "description": "Cómo empezar con la app de Canarito, probar un aviso y pedir ayuda.",
        "h1": "Ayuda de la app de Canarito", "updated": "Última actualización: 13 de diciembre de 2026.",
        "intro": "Canarito hace sonar tu iPhone cuando llega una alerta temprana de sismo para tu zona. Funciona con el servidor de Canarito apenas la instalas. Es gratis, sin cuentas y sin compras.",
        "sections": (
            ("Empezar", (
                "Abre la app, toca Continuar y permite las notificaciones y la ubicación «Siempre». Lee qué guarda el servidor de Canarito y toca Aceptar. No necesitas un QR ni un servidor.",
                "Sin ubicación la app no se puede unir al servidor de Canarito, porque no sabría de qué zona avisarte. Solo se envía tu posición redondeada a 1 km.",
            )),
            ("Usar un servidor propio", (
                "Es opcional. Si tú o alguien de confianza administra un servidor, toca «Usar mi propio servidor» en la primera pantalla de la política o en Ajustes. Escanea el QR que te da quien lo administra, o pega el enlace, y toca Vincular.",
            )),
            ("Probar que funciona", (
                "En Ajustes de la app, toca «Enviar aviso de prueba». En unos segundos llega una notificación de prueba. Puedes pedir una cada 10 minutos.",
            )),
            ("Si no llegan avisos", (
                "Revisa que las notificaciones de Canarito estén activas en los Ajustes del iPhone, y que el iPhone no esté en modo silencio: en silencio el aviso no suena.",
                "Si la app dice «Los avisos pueden no llegar», mira primero si estás en un país que no cubre el sistema de alertas que usa Canarito: está en la lista de países. Ahí Canarito no puede avisarte, y esperar no cambia nada. A 1,5 km o menos de la frontera con uno de esos países la app también lo dice, porque no sabe de qué lado estás, pero un aviso que llegue sí te llega. Si no es tu caso y acabas de unirte o de llegar a otra ciudad, espera unos minutos: el servidor está empezando a escuchar tu zona. Si sigue igual, escríbenos.",
                "Si usas un servidor propio y la app dice que el servidor o el receptor no responden, avisa a quien lo administra.",
            )),
            ("Si el servidor está lleno", (
                "El servidor de Canarito recibe un número limitado de teléfonos. Si no hay espacio, la app te lo dice y no te llegarán avisos por él. Vuelve a intentarlo más tarde o usa un servidor propio.",
            )),
            ("Contacto", (
                "Escríbenos a support@canarito.app.",
            )),
        ),
        "footer_left": "Canarito · código abierto, licencia MIT", "footer_right": "No es un sistema oficial de alertas.",
    },
    "en": {
        "path": "en/support/index.html", "home": "/en/", "other": "/support/", "other_label": "Español", "other_lang": "es", "locale": "en_US",
        "title": "Canarito support", "description": "How to start with the Canarito app, test an alert and get help.",
        "h1": "Canarito app support", "updated": "Last updated: 13 December 2026.",
        "intro": "Canarito sounds your iPhone when an earthquake early warning comes for your area. It works with the Canarito server as soon as you install it. It is free, with no accounts and no purchases.",
        "sections": (
            ("Start", (
                "Open the app, tap Continue, and allow notifications and location “Always”. Read what the Canarito server keeps and tap Accept. You do not need a QR code or a server.",
                "Without location the app cannot join the Canarito server, because it would not know which area to warn you about. Only your position rounded to 1 km is sent.",
            )),
            ("Use a server of your own", (
                "It is optional. If you or someone you trust runs a server, tap \"Use my own server\" on the first policy screen or in Settings. Scan the QR code that whoever runs it gives you, or paste the link, and tap Link.",
            )),
            ("Test that it works", (
                "In the app's Settings, tap \"Send a test alert\". A test notification arrives in a few seconds. You can ask for one every 10 minutes.",
            )),
            ("If alerts do not arrive", (
                "Check that notifications for Canarito are on in the iPhone Settings, and that the iPhone is not in silent mode: in silent mode the alert does not sound.",
                "If the app says \"Alerts may not arrive\", first check whether you are in a country that the alert system Canarito uses does not cover: see the list of countries. There Canarito cannot alert you, and waiting does not change it. Within 1.5 km of a border with one of those countries the app says so too, because it cannot tell which side you are on, but an alert that comes still reaches you. If that is not your case and you just joined or got to another city, wait a few minutes: the server is starting to listen to your area. If it stays that way, write to us.",
                "If you use a server of your own and the app says the server or the receptor is not responding, tell whoever runs it.",
            )),
            ("If the server is full", (
                "The Canarito server takes a limited number of phones. If there is no room, the app tells you and no alerts will reach you through it. Try again later or use a server of your own.",
            )),
            ("Contact", (
                "Write to support@canarito.app.",
            )),
        ),
        "footer_left": "Canarito · open source, MIT license", "footer_right": "Not an official alert system.",
    },
}


def linked(paragraph):
    """The paragraph escaped, with the addresses of DOC_LINKS made into links."""
    html = escape(paragraph)
    for shown, target in DOC_LINKS.items():
        html = html.replace(shown, f'<a href="{target}">{shown}</a>')
    return html


def privacy_page(lang, t):
    body = "".join(f"<h2>{escape(heading)}</h2>" + "".join(f"<p>{linked(paragraph)}</p>" for paragraph in paragraphs)
                   for heading, paragraphs in t["sections"])
    return f'''<!doctype html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(t["title"])}</title>
<meta name="description" content="{escape(t["description"])}">
<meta name="referrer" content="no-referrer">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="alternate" hreflang="{t["other_lang"]}" href="https://canarito.app{t["other"]}">
<meta property="og:title" content="{escape(t["title"])}">
<meta property="og:description" content="{escape(t["description"])}">
<meta property="og:image" content="https://canarito.app{PAGES[lang]["og"]}">
<meta property="og:locale" content="{t["locale"]}">
<link rel="stylesheet" href="/styles.css">
</head>
<body>
<div class="wrap">
<header>
  <a class="brand" href="{t["home"]}" aria-label="Canarito"><svg viewBox="0 0 100 100" aria-hidden="true"><path d="{BIRD}" fill="none" stroke="currentColor" stroke-width="10" stroke-linecap="round" stroke-linejoin="round"/></svg><span class="wm">Canarito</span></a>
  <a class="lang" href="{t["other"]}" hreflang="{t["other_lang"]}" lang="{t["other_lang"]}">{t["other_label"]}</a>
</header>
<main class="doc">
  <h1>{escape(t["h1"])}</h1>
  <p class="updated">{escape(t["updated"])}</p>
  <p class="lead">{escape(t["intro"])}</p>
  {body}
</main>
{footer(lang, t)}
</div>
</body>
</html>
'''


PLACEHOLDER = re.compile(r"\{[A-Z][A-Z0-9_]*\}")


MONTHS = {"es": ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
                 "noviembre", "diciembre"),
          "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                 "November", "December")}


def effective_date(lang):
    """The day the consent screen shows, in words; the placeholder itself while the app has none."""
    found = re.search(r'^ *static let policyStart = "(\d{4}-\d{2}-\d{2})"$', SHARED_SERVER.read_text(), re.MULTILINE)
    if not found:
        return "{EFFECTIVE_DATE}"
    day = date.fromisoformat(found.group(1))
    month = MONTHS[lang][day.month - 1]
    return f"{day.day} de {month} de {day.year}" if lang == "es" else f"{day.day} {month} {day.year}"


def rendered():
    """Every page of the site, as {path under public/: html}."""
    return ({strings["path"]: page(lang, strings) for lang, strings in PAGES.items()}
            | {strings["path"]: privacy_page(lang, strings).replace("{EFFECTIVE_DATE}", effective_date(lang))
               for lang, strings in [*PRIVACY.items(), *SUPPORT.items()]})


def unfilled(pages):
    """Sorted (path, placeholder) pairs still in the pages."""
    return sorted({(path, name) for path, html in pages.items() for name in PLACEHOLDER.findall(html)})


def main(arguments, public=PUBLIC):
    """Writes the site into public; 1 with nothing written when a placeholder is left and --draft is absent."""
    pages = rendered()
    left = unfilled(pages)
    if left and "--draft" not in arguments:
        print("Not written: fill these placeholders, or pass --draft for a copy that must not be deployed.", file=sys.stderr)
        for path, name in left:
            print(f"  {path}: {name}", file=sys.stderr)
        return 1
    for path, html in pages.items():
        target = public / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html)
    if left:
        print(f"Draft: {len(left)} placeholders left. Do not deploy.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
