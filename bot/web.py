#!/usr/bin/env python3
"""
Panel web de bot_papel.py, para verlo desde el móvil. Sin dependencias: solo la librería estándar de Python.

  py web.py alta                usuario, Authenticator y correo. Solo se puede hacer aquí, nunca desde la web
  py web.py correr              lo enciende en este ordenador (http://127.0.0.1:8787)
  py web.py publicar            le da una dirección https que solo abren tus dispositivos, con Tailscale
  py web.py publicar internet   lo mismo, pero la abre cualquiera que la sepa (la entrada es la misma)
  py web.py correo              manda un correo de prueba
  py web.py desbloquear         vuelve a dejar entrar, tras un bloqueo o muchos fallos
  py web.py trasladar           mete todo en traslado.tar.gz para llevarlo a un servidor

En Mac y Linux, python3 en vez de py.

Seguridad:
  - Se entra con el usuario y el código del Authenticator. No hay contraseña. Cada código vale una vez.
  - Cada entrada manda un correo, con un enlace para echar a todos y bloquear la web.
  - Solo escucha en este ordenador: a la red sale por Tailscale, siempre con https.
  - Puede ver, frenar, parar y arrancar. No enseña ni cambia la clave de OpenAI, ni toca límites ni saldos.
    Quitar el freno, parar y arrancar piden otra vez el código.
  - Todo lo suyo está en la carpeta acceso, que no va a git.
"""
from __future__ import annotations

import base64
import email.message
import getpass
import gzip
import hashlib
import hmac
import http.server
import ipaddress
import json
import os
import re
import secrets
import shutil
import smtplib
import sqlite3
import ssl
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.parse

import bot_papel as bot
from datos import AYUDA, TITULOS, WINDOWS, Datos

AQUI = os.path.dirname(os.path.abspath(__file__))
CARPETA = os.path.join(AQUI, "acceso")
PUERTO = 8787
NOMBRE = "Criptovigía"
MODOS = {"sin": "Sin IA", "con": "Con IA"}

DURA_SESION = 24 * 3600     # segundos; después hay que volver a entrar
DURA_EQUIPO = 180 * 86400   # cuánto se recuerda un dispositivo desde el que ya se ha entrado
FALLOS_LIBRES = 5           # a partir de aquí hay que esperar: 15 min, 30, 1 h, 2 h... hasta un día
FALLOS_IP = 10
ESPERA = 900
CUERPO_MAX = 2048
A_LA_VEZ = 32               # peticiones simultáneas


# ---------------------------------------------------------------- Authenticator (RFC 6238)
def codigo(secreto, paso):
    h = hmac.new(base64.b32decode(secreto), struct.pack(">Q", paso), "sha1").digest()
    o = h[-1] & 15
    return "%06d" % ((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10**6)


def paso_de(secreto, dado, ahora):
    """El intervalo de 30 s al que corresponde el código, con uno de margen a cada lado. None si no vale."""
    ahora, bueno = int(ahora // 30), None
    for p in (ahora - 1, ahora, ahora + 1):
        if hmac.compare_digest(codigo(secreto, p).encode(), dado.encode()):
            bueno = p
    return bueno


def huella(token):
    return hashlib.sha256(token.encode()).hexdigest()


def nombre_del_equipo(agente):
    """«Safari en iPhone». Solo nombres de esta lista: lo que mande el navegador no llega al correo tal cual."""
    donde = next((n for clave, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
                                     ("Mac OS", "Mac"), ("Linux", "Linux")) if clave in agente), "un equipo desconocido")
    quien = next((n for clave, n in (("Edg", "Edge"), ("OPR", "Opera"), ("SamsungBrowser", "Samsung Internet"), ("Firefox", "Firefox"),
                                     ("FxiOS", "Firefox"), ("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Safari", "Safari"))
                  if clave in agente), "Un navegador desconocido")
    return "%s en %s" % (quien, donde)


# ---------------------------------------------------------------- quién entra
class Acceso:
    """Usuario, códigos, sesiones, fallos y avisos. Todo lo que se guarda de un token es su huella."""

    def __init__(self, ruta, conf):
        self.conf, self.cerrojo = conf, threading.RLock()
        self.db = sqlite3.connect(ruta, check_same_thread=False)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS sesiones(huella TEXT PRIMARY KEY, creada REAL, vista REAL, ip TEXT, equipo TEXT);
            CREATE TABLE IF NOT EXISTS equipos(huella TEXT PRIMARY KEY, creado REAL);
            CREATE TABLE IF NOT EXISTS fallos(clave TEXT PRIMARY KEY, cuantos INTEGER, ultimo REAL, hasta REAL);
            CREATE TABLE IF NOT EXISTS accesos(hora REAL, que TEXT, ip TEXT, equipo TEXT);
            CREATE TABLE IF NOT EXISTS correos(id INTEGER PRIMARY KEY, hora REAL, asunto TEXT, texto TEXT,
                intentos INTEGER DEFAULT 0, proximo REAL, enviado REAL, fallo TEXT);
            CREATE TABLE IF NOT EXISTS varios(clave TEXT PRIMARY KEY, valor TEXT);
        """)

    # --- pequeñas cosas guardadas
    def leer(self, clave, si_no=None):
        x = self.db.execute("SELECT valor FROM varios WHERE clave=?", (clave,)).fetchone()
        return json.loads(x[0]) if x else si_no

    def poner(self, clave, valor):
        self.db.execute("INSERT OR REPLACE INTO varios VALUES(?,?)", (clave, json.dumps(valor)))

    def apuntar(self, que, ip, equipo, ahora):
        self.db.execute("INSERT INTO accesos VALUES(?,?,?,?)", (ahora, que, ip, equipo))
        self.db.execute("DELETE FROM accesos WHERE rowid <= (SELECT MAX(rowid) FROM accesos) - 1000")

    # --- fallos
    def esperando(self, clave, ahora):
        x = self.db.execute("SELECT hasta, ultimo FROM fallos WHERE clave=?", (clave,)).fetchone()
        if x and ahora > max(x[0], x[1] + 2 * 86400):  # dos días sin fallar: borrón y cuenta nueva
            self.db.execute("DELETE FROM fallos WHERE clave=?", (clave,))
            return False
        return bool(x) and ahora < x[0]

    def fallar(self, clave, ahora, libres=FALLOS_LIBRES):
        """Apunta un fallo. True si con este empieza una espera."""
        x = self.db.execute("SELECT cuantos FROM fallos WHERE clave=?", (clave,)).fetchone()
        n = (x[0] if x else 0) + 1
        espera = min(86400, ESPERA * 2 ** min(20, n - libres)) if n >= libres else 0
        self.db.execute("INSERT OR REPLACE INTO fallos VALUES(?,?,?,?)", (clave, n, ahora, ahora + espera))
        return bool(espera)

    # --- entrar
    def entrar(self, usuario, dado, ip, agente, equipo, ahora):
        """(token de sesión, token de equipo) o None. Desde fuera, todos los «no» son iguales."""
        con, visto = nombre_del_equipo(agente), huella(equipo or "")
        with self.cerrojo, self.db:
            conocido = bool(equipo) and bool(self.db.execute(
                "SELECT 1 FROM equipos WHERE huella=? AND creado>?", (visto, ahora - DURA_EQUIPO)).fetchone())
            # Cada dispositivo conocido lleva su cuenta: los fallos de un extraño no dejan fuera al dueño
            cuenta = "equipo:" + visto if conocido else "extraños"
            if self.leer("bloqueada") or self.esperando(cuenta, ahora) or not conocido and self.esperando("ip:" + ip, ahora):
                return None
            es_el = hmac.compare_digest(usuario.strip().lower().encode(), self.conf["usuario"].lower().encode())
            paso = paso_de(self.conf["secreto"], dado, ahora)
            if not es_el or paso is None or paso <= self.leer("ultimo_paso", 0):
                self.fallar("ip:" + ip, ahora, FALLOS_IP)
                if es_el and self.fallar(cuenta, ahora):
                    self.apuntar("Bloqueo por fallos seguidos", ip, con, ahora)
                    if ahora - self.leer("aviso_fallos", 0) > 3600:
                        self.poner("aviso_fallos", ahora)
                        self.avisar("Fallos seguidos en el panel del bot", "Alguien que sabe tu usuario ha fallado varias veces "
                                    "el código. No ha entrado, y ahora tiene que esperar para volver a probar.", ip, con, ahora)
                elif es_el:
                    self.apuntar("Código fallado", ip, con, ahora)
                return None
            self.poner("ultimo_paso", paso)
            self.db.execute("DELETE FROM fallos WHERE clave IN (?,?)", (cuenta, "ip:" + ip))
            token, equipo = secrets.token_urlsafe(32), equipo if conocido else secrets.token_urlsafe(32)
            self.db.execute("DELETE FROM sesiones WHERE creada < ?", (ahora - DURA_SESION,))
            self.db.execute("INSERT INTO sesiones VALUES(?,?,?,?,?)", (huella(token), ahora, ahora, ip, con))
            self.db.execute("INSERT OR IGNORE INTO equipos VALUES(?,?)", (huella(equipo), ahora))
            self.apuntar("Entrada" if conocido else "Entrada desde un dispositivo nuevo", ip, con, ahora)
            self.avisar("Entrada en el panel del bot", "Han entrado en el panel con tu usuario y un código válido%s."
                        % ("" if conocido else ", desde un dispositivo que no se había usado antes"), ip, con, ahora)
            return token, equipo

    def sesion(self, token, ahora):
        if not token:
            return None
        with self.cerrojo, self.db:
            x = self.db.execute("SELECT creada, vista FROM sesiones WHERE huella=?", (huella(token),)).fetchone()
            if not x or ahora - x[0] > DURA_SESION:
                return None
            if ahora - x[1] > 60:
                self.db.execute("UPDATE sesiones SET vista=? WHERE huella=?", (ahora, huella(token)))
            return {"creada": x[0], "caduca": x[0] + DURA_SESION}

    def confirmar(self, dado, token, ahora):
        """Otra vez el código, para lo que cambia algo. Devuelve el motivo si no vale. Con cinco fallos echa la sesión."""
        with self.cerrojo, self.db:
            paso, clave = paso_de(self.conf["secreto"], dado, ahora), "sesion:" + huella(token)
            if paso is not None and paso <= self.leer("ultimo_paso", 0):
                return "Ese código ya se ha usado. Espera al siguiente."
            if paso is None:
                if self.fallar(clave, ahora):
                    self.db.execute("DELETE FROM sesiones WHERE huella=?", (huella(token),))
                return "El código no es válido."
            self.poner("ultimo_paso", paso)
            self.db.execute("DELETE FROM fallos WHERE clave=?", (clave,))
            return None

    def salir(self, token):
        with self.cerrojo, self.db:
            self.db.execute("DELETE FROM sesiones WHERE huella=?", (huella(token),))

    def echar_a_todos(self, tambien_equipos=False):
        with self.cerrojo, self.db:
            self.db.execute("DELETE FROM sesiones")
            if tambien_equipos:
                self.db.execute("DELETE FROM equipos")

    # --- bloquear desde el correo
    def firma(self, caduca):
        return hmac.new(base64.b64decode(self.conf["firma"]), b"bloquear|%d" % caduca, "sha256").hexdigest()

    def permiso_de_bloqueo(self, ahora):
        caduca = int(ahora + 7 * 86400)
        return "%d.%s" % (caduca, self.firma(caduca))

    def bloquear(self, permiso, ip, agente, ahora):
        m = re.fullmatch(r"(\d{1,12})\.([0-9a-f]{64})", permiso)
        if not m or int(m[1]) < ahora or not hmac.compare_digest(self.firma(int(m[1])), m[2]):
            return False
        with self.cerrojo, self.db:
            self.poner("bloqueada", True)
            self.echar_a_todos(True)
            self.apuntar("Web bloqueada desde el correo", ip, nombre_del_equipo(agente), ahora)
        return True

    def desbloquear(self):
        with self.cerrojo, self.db:
            self.poner("bloqueada", False)
            self.db.execute("DELETE FROM fallos")

    # --- correo
    def avisar(self, asunto, que, ip, con, ahora):
        host = self.conf.get("host")
        self.poner_en_cola(asunto, "%s\n\nCuándo: %s\nCon: %s\nDirección IP: %s\n\nSi has sido tú, no hagas nada.\n\n%s" % (
            que, time.strftime("%d/%m/%Y a las %H:%M:%S", time.localtime(ahora)), con, ip,
            "Si no has sido tú, abre este enlace y pulsa «Bloquear». Cierra todas las sesiones y no deja entrar a nadie hasta "
            "que lo quites en el ordenador del bot, con «web.py desbloquear»:\nhttps://%s/#bloquear=%s"
            % (host, self.permiso_de_bloqueo(ahora)) if host else
            "Si no has sido tú, cierra web.py en el ordenador del bot y repite «web.py alta» para cambiar el Authenticator."), ahora)

    def poner_en_cola(self, asunto, texto, ahora):
        self.db.execute("INSERT INTO correos(hora, asunto, texto, proximo) VALUES(?,?,?,?)", (ahora, asunto, texto, ahora))
        self.db.execute("DELETE FROM correos WHERE hora < ?", (ahora - 30 * 86400,))

    def repartir(self, ahora, mandar=None):
        """Manda lo pendiente. Si falla, lo vuelve a intentar durante dos días."""
        with self.cerrojo:
            cola = self.db.execute("SELECT id, asunto, texto, intentos, hora FROM correos WHERE enviado IS NULL AND proximo<=? "
                                   "ORDER BY id LIMIT 5", (ahora,)).fetchall()
        for i, asunto, texto, intentos, hora in cola:
            try:
                (mandar or mandar_correo)(self.conf["correo"], asunto, texto)
                cambio = ("UPDATE correos SET enviado=?, fallo=NULL WHERE id=?", (ahora, i))
            except (OSError, smtplib.SMTPException, ValueError) as e:
                espera = min(3600, 30 * 2 ** min(10, intentos)) if ahora - hora < 2 * 86400 else 1e9
                cambio = ("UPDATE correos SET intentos=intentos+1, proximo=?, fallo=? WHERE id=?",
                          (ahora + espera, explicar_correo(e), i))
            with self.cerrojo, self.db:
                self.db.execute(*cambio)

    def resumen(self, token):
        with self.cerrojo:
            mia = huella(token)
            correo = self.db.execute("SELECT hora, enviado, fallo FROM correos ORDER BY id DESC LIMIT 1").fetchone()
            return {
                "usuario": self.conf["usuario"], "correo": self.conf["correo"]["para"],
                "ultimo_correo": dict(zip(("hora", "enviado", "fallo"), correo)) if correo else None,
                "sesiones": [{"creada": c, "vista": v, "ip": ip, "equipo": eq, "esta": h == mia} for h, c, v, ip, eq in self.db.execute(
                    "SELECT * FROM sesiones WHERE creada>? ORDER BY vista DESC", (time.time() - DURA_SESION,))],
                "accesos": [dict(zip(("hora", "que", "ip", "equipo"), x)) for x in self.db.execute(
                    "SELECT hora, que, ip, equipo FROM accesos ORDER BY rowid DESC LIMIT 40")]}


def explicar_correo(e):
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return "el servidor de correo no acepta la contraseña de aplicación"
    return bot.limpiar(e, 100)


def mandar_correo(c, asunto, texto):
    m = email.message.EmailMessage()
    m["Subject"], m["From"], m["To"] = asunto, "%s <%s>" % (NOMBRE, c["usuario"]), c["para"]
    m.set_content(texto)
    seguro = ssl.create_default_context()
    if c["puerto"] == 465:
        s = smtplib.SMTP_SSL(c["servidor"], 465, timeout=20, context=seguro)
    else:
        s = smtplib.SMTP(c["servidor"], c["puerto"], timeout=20)
    with s:
        if c["puerto"] != 465:
            s.starttls(context=seguro)
        s.login(c["usuario"], c["clave"])
        s.send_message(m)


# ---------------------------------------------------------------- lo que se ve
class Vista:
    """Convierte las carteras y los registros en lo que pinta la página."""
    PUNTOS = 320

    def __init__(self, carpeta=AQUI):
        self.carpeta, self.cerrojo = carpeta, threading.Lock()
        self.carteras = {"sin": Datos(carpeta), "con": Datos(os.path.join(carpeta, "ia"))}
        self.leido = 0.0
        base = os.path.join(carpeta, "bot_papel")
        self.freno, self.parar, self.arrancar = base + ".freno", base + ".parar", base + ".arrancar"

    def actualizar(self):
        if time.time() - self.leido > 1.5:
            for d in self.carteras.values():
                d.actualizar()
            self.leido = time.time()

    def curva(self, c, desde):
        v = [q for q in c if q[0] >= desde]
        paso = len(v) // self.PUNTOS + 1
        return [[round(t), round(x, 3)] for t, x in (v[::paso] + v[-1:] if paso > 1 else v)]

    def estado(self, modo, elegida, rango):
        with self.cerrojo:
            self.actualizar()
            d, ahora = self.carteras[modo], time.time()
            e, freno = d.estado, os.path.exists(self.freno)
            hay_clave = any(os.path.exists(os.path.join(self.carpeta, x, ".env")) for x in ("ia", "con-ia"))
            marcha = self.carteras["sin"].en_marcha()
            r = {"ahora": ahora, "modo": modo, "marcha": marcha, "freno": freno, "hay_clave": hay_clave, "error": bool(d.error),
                 "antigua": d.antigua, "elegida": elegida, "capital": bot.CAPITAL,
                 "saldos": {k: round(bot.saldo(x.estado["cartera"]), 2) if x.estado else None for k, x in self.carteras.items()},
                 "agentes": {n: [x[0], x[3]] for n, x in d.ultimas.items()}, "hay": bool(e)}
            if not e:
                return r
            c, todo = e["cartera"], elegida == "cartera"
            ganado, ventas, abiertas = bot.resultados(c), d.ventas(elegida), d.abiertas(elegida)
            saldo, ultima = bot.saldo(c), max(e["ultima"].values(), default=e["inicio"])
            fin = max((x[-1][0] for x in d.curvas.values() if x), default=ahora)
            desde = fin - rango if rango else 0
            otra = self.carteras["sin" if modo == "con" else "con"]
            hoy = [o for o in d.ventas("cartera") if o[3] >= time.mktime(time.strptime(c["dia"], "%Y-%m-%d"))]
            etapa = "5min" if elegida == "paciente" else "90s"
            r.update(
                ultima=ultima, inicio=e["inicio"], saldo=round(saldo, 2), inicio_dia=round(c["inicio_dia"], 2),
                ventas_hoy=len(hoy), no_compra=bot.por_que_no_compra(c, ahora, freno), caida=c["caida"], costes=round(c["costes"], 2),
                estrategias=[{"nombre": n, "titulo": TITULOS[n], "ayuda": AYUDA[n], "valor": round(ganado[n], 2),
                              "ventas": len(v), "ganadas": sum(o[5] > o[4] for o in v), "abiertas": len(d.abiertas(n)),
                              "apagada": n in bot.APAGADAS} for n in TITULOS if n != "cartera" for v in [d.ventas(n)]],
                serie=self.curva(d.curvas[elegida], desde),
                otra=self.curva(otra.curvas["cartera"], desde) if todo and otra.estado else [],
                marcas=[[round(o[3]), round(o[5] - o[4], 2), o[1]] for o in ventas if o[3] >= desde],
                abiertas=[self.abierta(p, ahora) for p in sorted(abiertas, key=lambda p: -p["hora"])],
                ventas=[{"moneda": o[1], "estrategia": o[0], "entrada": o[2], "salida": o[3], "puesto": round(o[4], 2),
                         "resultado": round(o[5] - o[4], 2), "pct": round(100 * (o[5] / o[4] - 1), 1), "motivo": o[6], "mint": o[7],
                         "traza": o[8]} for o in reversed(ventas[-300:])],
                total_ventas=len(ventas), sacado=round(sum(o[5] - o[4] for o in ventas), 2), ganadas=sum(o[5] > o[4] for o in ventas),
                motivos=self.motivos(d, e, elegida) if modo == "con" else self.motivos_filtro(e, etapa), etapa=etapa)
            if modo == "con":
                g = e["gasto_ia"]
                r["gasto_ia"] = [round(g["usd"], 4) if g["dia"] == time.strftime("%Y-%m-%d") else 0, bot.GASTO_IA_DIA]
            mejor = max([o[5] - o[4] for o in d.ventas("cartera")], default=0)
            r["veredicto"] = bot.veredicto(c, d.dias, len(d.ventas("cartera")), saldo - bot.CAPITAL - mejor)
            return r

    @staticmethod
    def abierta(p, ahora):
        vale, orden = bot.valor(p), bot.ordenes(p, ahora)
        return {"moneda": p["simbolo"], "estrategia": p["estrategia"], "hora": p["hora"], "puesto": round(p["coste"], 2),
                "vale": round(vale, 2), "resultado": round(vale - p["coste"], 2), "pct": round(100 * (vale / p["coste"] - 1), 1),
                "precio_pct": round(100 * (p["ultimo"] / p["entrada"] - 1), 1), "mint": p["mint"], "traza": p.get("traza", ""),
                "plan": [round(100 * orden[0]), round(100 * orden[1])] if orden else None, "aguanta": bool(orden and orden[2]),
                "porque": p.get("porque") or ""}

    @staticmethod
    def motivos_filtro(e, etapa):
        """Cuántas nuevas hay por motivo y qué habrían dado, de media, al comprarlas."""
        vistas = e["seguidas"][etapa]
        r = [{"motivo": "Pasa el filtro" if k == "SÍ" else k[0].upper() + k[1:], "cuantas": v, "si": k == "SÍ",
              "media": round(100 * vistas[k][1] / vistas[k][0], 1) if vistas.get(k) and vistas[k][0] else None}
             for k, v in e["motivos"][etapa].items()]
        return sorted(r, key=lambda x: (not x["si"], -x["cuantas"]))

    @staticmethod
    def motivos(d, e, elegida):
        todo, r = elegida == "cartera", []
        sigue = [f["decision"] for f in e["sombra"].values() if todo or f["estrategia"] == elegida]
        media = lambda x: round(100 * sum(x) / len(x), 1) if x else None
        for titulo, clave in (("Sí, muy claro", "alta"), ("Sí", "media"), ("No", "no")):
            x = [y[2] for y in d.ia if y[1] == clave and (todo or y[0] == elegida)]
            r.append({"motivo": titulo, "cuantas": len(x) + sigue.count(clave), "si": clave != "no", "media": media(x)})
        x = [y for y in d.ventas_ia if todo or y[0] == elegida]
        return r + [{"motivo": t, "cuantas": len(x), "si": None, "media": media([y[i] for y in x])}
                    for t, i in (("Vendiendo ella", 1), ("Las mismas, con las reglas", 2))]

    def registro(self, modo, elegida, vista, agente, busca, n=250):
        with self.cerrojo:
            self.actualizar()
            r = []
            for x in reversed(self.carteras[modo].lineas):
                _, quien, marca, texto = x
                if (marca == "rechazadas") != (vista == "rechazadas") or agente and quien != agente:
                    continue
                if vista == "operaciones" and quien != "EJECUTOR" and marca != "cartera":
                    continue
                if vista != "rechazadas" and elegida not in ("cartera", marca):
                    continue
                if busca and busca not in " ".join((quien, marca, texto)).lower():
                    continue
                r.append(x)
                if len(r) == n:
                    break
            return {"lineas": r}

    # --- órdenes
    def frenar(self, puesto):
        if puesto:
            open(self.freno, "w").close()
        elif os.path.exists(self.freno):
            os.remove(self.freno)

    def mover_bot(self, encender):
        """Lo mismo que los botones del panel de escritorio."""
        marcha = self.carteras["sin"].en_marcha()
        if encender == marcha:
            return
        if not encender:
            open(self.parar, "w").close()
        elif os.environ.get("BOT_SERVICIO"):  # en el servidor lo arranca el sistema al ver este archivo
            open(self.arrancar, "w").close()
        else:
            python = os.path.join(sys.base_prefix, "python.exe") if WINDOWS else sys.executable
            aparte = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
            subprocess.Popen([python, os.path.join(self.carpeta, "bot_papel.py"), "correr"], cwd=self.carpeta,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **aparte)


# ---------------------------------------------------------------- cambios del código (git)
class Cambios:
    LINEAS = 400  # por archivo
    MENOS = ("--", ".", ":!auditoria/datos")  # esas copias de datos solo están enteras en el historial

    def __init__(self, carpeta=AQUI):
        self.carpeta, self.programa = carpeta, shutil.which("git")

    def git(self, *orden):
        if not self.programa:
            raise OSError("falta git en el ordenador del bot")
        r = subprocess.run([self.programa, "-C", self.carpeta, "-c", "safe.directory=*", "-c", "core.quotepath=off",
                            "-c", "core.autocrlf=false", "-c", "core.pager=cat", *orden], capture_output=True, timeout=20,
                           stdin=subprocess.DEVNULL, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0"),
                           **({"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}))
        if r.returncode:
            raise OSError(bot.limpiar(r.stderr.decode("utf-8", "replace"), 200))
        return r.stdout.decode("utf-8", "replace")

    def poner_al_dia(self):
        """Trae el historial que viene en historial.bundle, sin tocar ningún archivo. Devuelve qué ha hecho."""
        paquete = os.path.join(self.carpeta, "historial.bundle")
        if not self.programa or not os.path.exists(paquete):
            return "sin git en este ordenador" if not self.programa else "sin historial.bundle"
        if not os.path.exists(os.path.join(self.carpeta, ".git")):
            self.git("init", "-q")
            self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("fetch", "-q", paquete, "main:refs/remotes/entrega/main", "--force")
        try:
            aqui = self.git("rev-parse", "--verify", "-q", "HEAD").strip()
        except OSError:
            aqui = None
        nuevo = self.git("rev-parse", "refs/remotes/entrega/main").strip()
        if aqui == nuevo:
            return "al día"
        if aqui and self.git("merge-base", aqui, nuevo).strip() != aqui:
            return "tienes cambios guardados que no están en la entrega: no toco nada"
        self.git("reset", "-q", nuevo)  # mueve el historial; los archivos se quedan como están
        return "historial actualizado"

    def lista(self):
        if not self.programa:
            return {"falta": "git"}
        if not os.path.exists(os.path.join(self.carpeta, ".git")):
            return {"falta": "historial"}
        r = []
        for x in self.git("log", "-n", "300", "--format=%x1e%h%x1f%ct%x1f%s%x1f%b%x1f", "--shortstat").split("\x1e")[1:]:
            corto, hora, titulo, cuerpo, cifras = x.split("\x1f")
            n = {k: int(v) for v, k in re.findall(r"(\d+) (file|insertion|deletion)", cifras)}
            r.append({"id": corto, "hora": int(hora), "titulo": titulo, "cuerpo": cuerpo.strip(), "archivos": n.get("file", 0),
                      "mas": n.get("insertion", 0), "menos": n.get("deletion", 0)})
        return {"cambios": r, "sin_guardar": len(self.git("status", "--porcelain", "-uno", *self.MENOS).splitlines())}

    def uno(self, cual):
        if cual == "ahora":
            texto = self.git("diff", "HEAD", "--no-color", "--no-ext-diff", "--no-textconv", *self.MENOS)
        elif re.fullmatch(r"[0-9a-f]{7,40}", cual):
            texto = self.git("show", cual, "--format=", "--no-color", "--no-ext-diff", "--no-textconv", "--first-parent", "-m")
        else:
            raise ValueError("cambio no válido")
        r = []
        for x in re.split(r"(?m)^diff --git ", texto)[1:]:
            lineas = x.splitlines()
            nombre = next((y[6:] for y in lineas if y.startswith(("+++ b/", "--- a/")) and y[6:]), None) or lineas[0].split(" b/")[-1]
            i = next((i for i, y in enumerate(lineas) if y.startswith("@@")), None)
            cuerpo = lineas[i:] if i is not None else []
            r.append({"archivo": nombre, "mas": sum(y[:1] == "+" for y in cuerpo), "menos": sum(y[:1] == "-" for y in cuerpo),
                      "nuevo": any(y.startswith("new file") for y in lineas[:4]), "borrado": any(y.startswith("deleted file") for y in lineas[:4]),
                      "lineas": [y[:400] for y in cuerpo[:self.LINEAS]], "quedan": max(0, len(cuerpo) - self.LINEAS)})
        return {"archivos": r}


# ---------------------------------------------------------------- servidor
TIPOS = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".png": "image/png", ".webmanifest": "application/manifest+json"}
CABECERAS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
                               "manifest-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
    "Strict-Transport-Security": "max-age=31536000", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer", "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()"}


class Error(Exception):
    def __init__(self, estado, texto):
        super().__init__(texto)
        self.estado = estado


class Peticion(http.server.BaseHTTPRequestHandler):
    protocol_version, timeout = "HTTP/1.1", 20

    def version_string(self):
        return "web"

    def log_message(self, *_):
        pass

    # --- quién y desde dónde
    def ip(self):
        """La del visitante. Lo que diga X-Forwarded-For solo se cree si lo manda Tailscale, desde este ordenador."""
        propia = self.client_address[0]
        if ipaddress.ip_address(propia).is_loopback:
            try:
                return str(ipaddress.ip_address((self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()))
            except ValueError:
                pass
        return propia

    def galleta(self, nombre):
        for x in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = x.strip().partition("=")
            if k == nombre and re.fullmatch(r"[\w-]{20,100}", v):
                return v
        return None

    def comprobar_origen(self):
        s, host = self.server, self.headers.get("Host", "")
        if host not in s.hosts:
            raise Error(421, "Esta dirección no es la del panel.")
        if self.command == "POST":
            if self.headers.get("Origin") != ("http://" if host in s.locales else "https://") + host:
                raise Error(403, "La petición no viene del panel.")
            if (self.headers.get("Content-Type") or "").split(";")[0] != "application/json":
                raise Error(415, "Formato no admitido.")

    def cuerpo(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 <= n <= CUERPO_MAX or self.headers.get("Transfer-Encoding"):
            raise Error(413, "Petición demasiado grande.")
        try:
            x = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise Error(400, "Petición no válida.")
        if not isinstance(x, dict):
            raise Error(400, "Petición no válida.")
        return x

    # --- responder
    def responder(self, estado, cuerpo, tipo="application/json; charset=utf-8", galletas=(), cache="no-store"):
        if not isinstance(cuerpo, bytes):
            cuerpo = json.dumps(cuerpo, ensure_ascii=False, separators=(",", ":")).encode()
        comprimir = len(cuerpo) > 1000 and tipo != "image/png" and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if comprimir:
            cuerpo = gzip.compress(cuerpo, 5)
        self.send_response(estado)
        for k, v in CABECERAS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", cache)
        if self.close_connection:
            self.send_header("Connection", "close")
        if comprimir:
            self.send_header("Content-Encoding", "gzip")
        for x in galletas:
            self.send_header("Set-Cookie", x)
        self.end_headers()
        self.wfile.write(cuerpo)

    @staticmethod
    def hacer_galleta(nombre, valor, dura):
        return "%s=%s; Path=/; Max-Age=%d; Secure; HttpOnly; SameSite=Strict" % (nombre, valor, dura)

    def atender(self):
        s = self.server
        if not s.hueco.acquire(blocking=False):
            self.close_connection = True
            return self.responder(503, {"error": "Demasiadas peticiones a la vez."})
        try:
            self.comprobar_origen()
            url = urllib.parse.urlsplit(self.path)
            if self.command == "GET" and url.path in s.archivos:
                return self.responder(200, s.archivos[url.path], TIPOS[os.path.splitext(url.path)[1] or ".html"], cache="no-cache")
            if not url.path.startswith("/api/"):
                raise Error(404, "No existe.")
            pedido = self.cuerpo() if self.command == "POST" else {
                k: v[-1][:100] for k, v in urllib.parse.parse_qs(url.query[:1000]).items()}
            self.api(self.command, url.path[5:], pedido)
        except Error as e:
            self.close_connection = True  # puede quedar cuerpo sin leer: que no se tome por otra petición
            self.responder(e.estado, {"error": str(e)})
        except (BrokenPipeError, ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as e:
            print("fallo en la web: %s: %s" % (type(e).__name__, bot.limpiar(e, 200)), file=sys.stderr, flush=True)
            self.close_connection = True
            self.responder(500, {"error": "Algo ha fallado en el servidor."})
        finally:
            s.hueco.release()

    do_GET = do_POST = atender

    # --- lo que se puede pedir
    def api(self, metodo, que, x):
        s, ahora, agente = self.server, time.time(), self.headers.get("User-Agent") or ""
        texto = lambda k, n=100: x[k][:n] if isinstance(x.get(k), str) else ""
        if (metodo, que) == ("POST", "entrar"):
            r = s.acceso.entrar(texto("usuario"), re.sub(r"\s", "", texto("codigo", 20)), self.ip(), agente,
                                self.galleta("__Host-equipo"), ahora)
            if not r:
                time.sleep(0.4)
                raise Error(401, "El usuario o el código no valen. Cada código sirve una sola vez, y tras varios fallos hay que "
                                 "esperar 15 minutos o más.")
            s.despierta.set()
            return self.responder(200, {"bien": True}, galletas=[
                self.hacer_galleta("__Host-sesion", r[0], DURA_SESION), self.hacer_galleta("__Host-equipo", r[1], DURA_EQUIPO)])
        if (metodo, que) == ("POST", "bloquear"):
            if not s.acceso.bloquear(texto("permiso"), self.ip(), agente, ahora):
                time.sleep(0.4)
                raise Error(403, "Este enlace ya no vale.")
            return self.responder(200, {"bien": True})

        token = self.galleta("__Host-sesion")
        sesion = s.acceso.sesion(token, ahora)
        if not sesion:
            raise Error(401, "entrar")
        modo = texto("modo") if texto("modo") in MODOS else "sin"
        elegida = texto("estrategia") if texto("estrategia") in TITULOS else "cartera"
        if metodo == "GET":
            if que == "estado":
                rango = int(texto("rango")) if re.fullmatch(r"\d{1,8}", texto("rango")) else 0
                return self.responder(200, dict(s.vista.estado(modo, elegida, rango), caduca=sesion["caduca"]))
            if que == "registro":
                vista = texto("vista") if texto("vista") in ("todo", "operaciones", "rechazadas") else "todo"
                return self.responder(200, s.vista.registro(modo, elegida, vista, texto("agente"), texto("busca").lower()))
            if que == "cambios":
                try:
                    return self.responder(200, s.cambios.uno(texto("cual")) if texto("cual") else s.cambios.lista())
                except (OSError, ValueError, subprocess.TimeoutExpired) as e:
                    raise Error(400, "No puedo leer los cambios: %s" % bot.limpiar(e, 120))
            if que == "acceso":
                return self.responder(200, s.acceso.resumen(token))
        elif metodo == "POST":
            if que == "salir":
                s.acceso.salir(token)
                return self.responder(200, {"bien": True}, galletas=[self.hacer_galleta("__Host-sesion", "", 0)])
            if que == "echar":
                s.acceso.echar_a_todos()
                return self.responder(200, {"bien": True}, galletas=[self.hacer_galleta("__Host-sesion", "", 0)])
            if que in ("freno", "bot"):
                puesto = x.get("puesto") is True
                if que == "bot" or not puesto:  # frenar es lo único que no pide el código: tiene que ser rápido
                    motivo = s.acceso.confirmar(re.sub(r"\s", "", texto("codigo", 20)), token, ahora)
                    if motivo:
                        raise Error(403, motivo)
                (s.vista.frenar if que == "freno" else s.vista.mover_bot)(puesto)
                with s.acceso.cerrojo, s.acceso.db:
                    s.acceso.apuntar({("freno", True): "Freno puesto", ("freno", False): "Freno quitado", ("bot", True): "Bot arrancado",
                                      ("bot", False): "Bot parado"}[que, puesto], self.ip(), nombre_del_equipo(agente), ahora)
                return self.responder(200, {"bien": True})
        raise Error(404, "No existe.")


class Servidor(http.server.ThreadingHTTPServer):
    daemon_threads, request_queue_size = True, 64

    def __init__(self, conf, carpeta=AQUI, puerto=PUERTO, acceso=None):
        super().__init__(("127.0.0.1", puerto), Peticion)
        puerto = self.server_address[1]
        self.locales = {"127.0.0.1:%d" % puerto, "localhost:%d" % puerto}
        self.hosts = self.locales | ({conf["host"]} if conf.get("host") else set())
        self.hueco, self.despierta = threading.BoundedSemaphore(A_LA_VEZ), threading.Event()
        self.acceso = Acceso(os.path.join(acceso or CARPETA, "web.db"), conf)
        self.vista, self.cambios = Vista(carpeta), Cambios(carpeta)
        self.archivos, web = {}, os.path.join(AQUI, "web")
        for x in os.listdir(web):  # se leen al arrancar: no hay forma de pedir otro archivo
            if os.path.splitext(x)[1] in TIPOS:
                with open(os.path.join(web, x), "rb") as f:
                    self.archivos["/" + x] = f.read()
        self.archivos["/"] = self.archivos.pop("/index.html")

    def handle_error(self, *_):
        pass  # alguien ha cortado a medias

    def cartero(self):
        while True:
            self.despierta.wait(30)
            self.despierta.clear()
            try:
                self.acceso.repartir(time.time())
            except sqlite3.Error as e:
                print("fallo con el correo: %s" % bot.limpiar(e, 200), file=sys.stderr, flush=True)


# ---------------------------------------------------------------- órdenes de la terminal
def leer_conf():
    try:
        with open(os.path.join(CARPETA, "web.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def guardar_conf(conf):
    os.makedirs(CARPETA, mode=0o700, exist_ok=True)
    ruta = os.path.join(CARPETA, "web.json")
    with open(os.open(ruta + ".nuevo", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False, indent=1)
    os.replace(ruta + ".nuevo", ruta)


def pedir_correo(conf):
    print("\nCorreo desde el que se mandan los avisos. Con Gmail hace falta una contraseña de aplicación:")
    print("  1. Activa la verificación en dos pasos de tu cuenta de Google.")
    print("  2. Crea la contraseña en https://myaccount.google.com/apppasswords")
    while True:
        usuario = input("Tu correo: ").strip()
        if not re.fullmatch(r"[^@\s<>,;]+@[^@\s<>,;]+\.[a-zA-Z]{2,}", usuario):
            print("Eso no parece un correo.")
            continue
        servidor, puerto = "smtp.gmail.com", 465
        if not usuario.lower().endswith(("@gmail.com", "@googlemail.com")):
            servidor = input("Servidor de salida (SMTP) [smtp.gmail.com]: ").strip() or servidor
            puerto = int(input("Puerto, 465 o 587 [465]: ").strip() or 465)
        clave = getpass.getpass("Contraseña de aplicación (no se ve al escribirla): ").replace(" ", "")
        c = {"servidor": servidor, "puerto": puerto, "usuario": usuario, "clave": clave, "para": usuario}
        print("Mando un correo de prueba...")
        try:
            mandar_correo(c, "Prueba del panel del bot", "Si lees esto, los avisos de entrada funcionan.")
        except (OSError, smtplib.SMTPException, ValueError) as e:
            print("No ha salido: %s. Repetimos." % explicar_correo(e))
            continue
        print("Enviado a %s. Mira que haya llegado, también en spam." % usuario)
        conf["correo"] = c
        return


def alta():
    import qr
    conf = leer_conf() or {}
    if conf.get("secreto") and input("Ya hay un Authenticator asociado. ¿Cambiarlo? El de antes deja de valer (s/N): ").strip().lower() != "s":
        return 0
    while True:
        usuario = input("Usuario para entrar (mejor uno que nadie adivine): ").strip()
        if re.fullmatch(r"[\w.@-]{4,60}", usuario):
            break
        print("De 4 a 60 letras o números, sin espacios.")
    secreto = base64.b32encode(secrets.token_bytes(20)).decode()
    url = "otpauth://totp/%s:%s?secret=%s&issuer=%s" % (*(urllib.parse.quote(x) for x in (NOMBRE, usuario)), secreto, urllib.parse.quote(NOMBRE))
    if WINDOWS:
        os.system("")  # enciende los colores de la consola
    print("\nEscanéalo con tu app Authenticator:\n\n%s\n" % qr.dibujar(url))
    print("Si no puedes escanearlo, escribe esta clave en la app: %s\n" % " ".join(re.findall("....", secreto)))
    while paso_de(secreto, re.sub(r"\s", "", input("Código que sale en la app: ")), time.time()) is None:
        print("No coincide. Mira que la hora del móvil y la de este ordenador estén bien.")
    conf.update(usuario=usuario, secreto=secreto, firma=base64.b64encode(secrets.token_bytes(32)).decode())
    if not conf.get("correo"):
        pedir_correo(conf)
    guardar_conf(conf)
    a = Acceso(os.path.join(CARPETA, "web.db"), conf)
    a.echar_a_todos(True)
    a.desbloquear()
    print("\nListo. Borra esta pantalla: quien vea el código QR puede asociar su móvil.\nSiguiente: %s web.py correr" % bot.PYTHON)
    return 0


def correr():
    os.umask(0o077)
    conf = leer_conf()
    if not conf or not conf.get("secreto") or not conf.get("correo"):
        print("Primero: %s web.py alta" % bot.PYTHON)
        return 1
    try:
        s = Servidor(conf)
    except OSError as e:
        print("No puedo abrir el puerto %d (%s). ¿Ya está encendido en otra ventana?" % (PUERTO, bot.limpiar(e, 80)))
        return 1
    try:
        print("Cambios del código: %s" % s.cambios.poner_al_dia())
    except (OSError, subprocess.TimeoutExpired) as e:
        print("Cambios del código: no puedo leerlos (%s)" % bot.limpiar(e, 120))
    threading.Thread(target=s.cartero, daemon=True).start()
    print("Encendido. %s" % ("https://%s" % conf["host"] if conf.get("host") else
                             "http://127.0.0.1:%d. Para el móvil: %s web.py publicar" % (PUERTO, bot.PYTHON)), flush=True)
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def direccion(host):
    """Guarda la dirección https por la que se llega, y la enseña."""
    import qr
    conf = leer_conf()
    if not conf or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host):
        print("Esa dirección no vale." if conf else "Primero: %s web.py alta" % bot.PYTHON)
        return 1
    guardar_conf(dict(conf, host=host))
    if WINDOWS:
        os.system("")
    print("\nAbre esto en el móvil:\n\n%s\n\nhttps://%s\n\nSi web.py estaba encendido, apágalo y vuelve a encenderlo." % (qr.dibujar("https://" + host), host))
    return 0


def publicar(como):
    programa = shutil.which("tailscale") or next((x for x in (r"C:\Program Files\Tailscale\tailscale.exe",
                                                             "/Applications/Tailscale.app/Contents/MacOS/Tailscale") if os.path.exists(x)), None)
    conf = leer_conf()
    if not conf:
        print("Primero: %s web.py alta" % bot.PYTHON)
        return 1
    if not programa:
        print("Falta Tailscale, gratis para uso personal: https://tailscale.com/download\nInstálalo aquí y en el móvil con la misma cuenta, y repite.")
        return 1
    if como == "internet":
        print("Cualquiera que sepa la dirección verá la pantalla de entrada. Sin esto, solo la ven tus dispositivos.")
        if input("¿Abrirla a internet? (s/N): ").strip().lower() != "s":
            return 0
    subprocess.run([programa, "serve", "reset"], capture_output=True)
    if subprocess.run([programa, "funnel" if como == "internet" else "serve", "--bg", str(PUERTO)]).returncode:
        print("Tailscale no ha podido. Sigue lo que dice arriba y repite.")
        return 1
    try:
        host = json.loads(subprocess.run([programa, "status", "--json"], capture_output=True, text=True, encoding="utf-8").stdout)["Self"]["DNSName"].rstrip(".")
    except (ValueError, KeyError, TypeError):
        host = ""
    if not re.fullmatch(r"[a-z0-9.-]+\.ts\.net", host):
        print("No consigo leer la dirección. Mírala con: tailscale status")
        return 1
    return direccion(host)


def trasladar():
    """Todo lo que hace falta en otro ordenador, con las carteras tal como están."""
    vista = Vista()
    if vista.carteras["sin"].en_marcha():
        print("Para antes el bot, para que las carteras no sigan cambiando aquí.")
        return 1
    destino, temporal = os.path.join(AQUI, "traslado.tar.gz"), os.path.join(AQUI, "traslado.tmp")
    shutil.rmtree(temporal, ignore_errors=True)
    os.umask(0o077)
    for x in ("bot_papel.db", "laboratorio.db", os.path.join("ia", "bot_papel.db"), os.path.join("acceso", "web.db")):
        if os.path.exists(os.path.join(AQUI, x)):
            os.makedirs(os.path.dirname(os.path.join(temporal, x)), exist_ok=True)
            a, b = sqlite3.connect(os.path.join(AQUI, x)), sqlite3.connect(os.path.join(temporal, x))
            a.backup(b)  # copia coherente, con lo que aún esté en el diario
            a.close(), b.close()
    sueltos = [x for x in os.listdir(AQUI) if x.endswith((".py", ".md", ".bundle")) or x in ("ajustes.json", "ajustes.ejemplo.json", ".gitignore")]
    sueltos += ["web", "servidor", "bot_papel.log", os.path.join("ia", "bot_papel.log"), os.path.join("ia", ".env"), os.path.join("con-ia", ".env"),
                os.path.join("acceso", "web.json")]
    if os.path.exists(destino):
        os.remove(destino)
    with tarfile.open(destino, "w:gz") as t:
        for x in sueltos:
            if os.path.exists(os.path.join(AQUI, x)):
                t.add(os.path.join(AQUI, x), "criptovigia/" + x.replace(os.sep, "/"), filter=lambda i: None if "__pycache__" in i.name else i)
        if os.path.exists(temporal):
            for raiz, _, archivos in os.walk(temporal):
                for x in archivos:
                    ruta = os.path.join(raiz, x)
                    t.add(ruta, "criptovigia/" + os.path.relpath(ruta, temporal).replace(os.sep, "/"))
    shutil.rmtree(temporal, ignore_errors=True)
    print("Hecho: %s (%.1f MB)\nLleva dentro tu clave de OpenAI y el acceso a la web: bórralo de aquí en cuanto lo hayas copiado." % (
        destino, os.path.getsize(destino) / 1e6))
    return 0


def main(orden):
    if orden[:1] == ["alta"]:
        return alta()
    if orden[:1] == ["correr"]:
        return correr()
    if orden[:1] == ["publicar"]:
        return publicar(orden[1] if len(orden) > 1 else "")
    if orden[:1] == ["direccion"] and len(orden) == 2:
        return direccion(orden[1])
    if orden[:1] == ["trasladar"]:
        return trasladar()
    if orden[:1] in (["correo"], ["desbloquear"]):
        conf = leer_conf()
        if not conf:
            print("Primero: %s web.py alta" % bot.PYTHON)
            return 1
        if orden[0] == "correo":
            pedir_correo(conf)
            guardar_conf(conf)
        else:
            Acceso(os.path.join(CARPETA, "web.db"), conf).desbloquear()
            print("Desbloqueada: ya se puede entrar.")
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
