#!/usr/bin/env python3
"""
Criptovigía: bot de memecoins de Solana EN SIMULADO: precios reales, dinero ficticio.

  python3 bot_papel.py comprobar   prueba que las fuentes responden (hazlo primero)
  python3 bot_papel.py correr      arranca el bot (Ctrl+C para parar; retoma donde lo dejó)
  python3 bot_papel.py informe     resultados
En Windows es igual, con "py" en lugar de "python3".

Lleva a la vez dos carteras iguales de 200 $ ficticios, que ven las mismas monedas en el
mismo segundo y siguen las mismas reglas:
  sin IA   compra todo lo que pasa las reglas
  con IA   un modelo de OpenAI dice no, sí o sí muy claro, y luego decide cuándo
           vender: pone a cada moneda un objetivo y un suelo, los va ajustando o la vende ya.
           No puede saltarse el stop de emergencia. Si no contesta, se vende con las reglas
La segunda solo funciona con una clave de OpenAI, que se pone desde la app.

Cuatro estrategias, y cada operación queda marcada con la suya:
  tendencia  monedas con volumen y subiendo, de 15 minutos a 30 días
  nuevas     recién creadas en Pump.fun: decide a los 90 segundos, desde 3 SOL
  amplio     igual que "nuevas", pero de 1 a 3 SOL
  paciente   igual que "nuevas", pero decide a los 5 minutos
Compran todas menos las que estén en APAGADAS, que solo se observan y se miden.
Cada señal, se compre o no, y unas cuantas monedas al azar van a laboratorio.db con el recorrido de su precio.
El informe completo sale con: py informe.py

También sigue a las monedas recién creadas, compradas o no, con una compra imaginaria de
10 $ y las mismas reglas de venta. Sirve para dos cosas: saber si el filtro tira monedas
buenas y comparar cada estrategia con comprar a ciegas.

Cada moneda que se consulta a la IA, comprada o no, se sigue con una compra imaginaria de 15 $:
así el informe dice si acierta al comprar y si vende mejor que las reglas. Lo que cobra la API se resta de la cartera con IA.

Reparto del trabajo:
  JEFE      siempre            reparte las tareas según la agenda y vigila los fallos
  SCOUT     en vivo y cada 12 s encuentra monedas nuevas y en tendencia
  FILTRO    al nacer cada una  primer veto, al instante
  ANALISTA  cada 2, 10 y 30 s  observa cada moneda, dice SÍ o NO y sigue a las rechazadas
  RIESGO    antes de comprar   revisa contrato, reparto, si pueden llevarse la liquidez y los
                               antecedentes del creador en RugCheck;
                               aplica los topes de la cartera
  IA        tras el riesgo     dice no, media o alta; si falla, no se compra
            con cada posición  vende, o pone el objetivo y el suelo
  EJECUTOR  lectura siguiente  hace las compras y ventas ficticias
  SALIDAS   en cada lectura    decide cuándo vender
  DIARIO    cada 5 min         apunta el saldo y cierra cada día

Registros, una línea por decisión con hora, agente, estrategia y motivo:
  bot_papel.log          todo junto (lo de la cartera con IA, en la carpeta ia)
  logs/operaciones.log   solo compras, ventas y paradas, con todos los datos
  logs/tendencia.log, nuevas.log, amplio.log, paciente.log   cada estrategia
  logs/filtro.log        las rechazadas nada más nacer
  logs/rechazadas.log    qué habría pasado al comprar cada moneda

Seguridad:
  - No hay cartera real ni código para firmar o enviar operaciones.
  - Los límites de riesgo se aplican aquí, no en la app, y se cambian en ajustes.json dentro de unos márgenes.
  - Si falta un dato crítico (contrato, antecedentes, reparto), no se compra.
  - La única clave es la de OpenAI, en el archivo ia/.env. Solo se manda a api.openai.com.
  - Sin dependencias: solo la librería estándar de Python.
  - Solo se conecta a los hosts de HOSTS, para leer datos públicos y consultar a la IA.
  - Todo se guarda junto a este archivo, legible solo por ti.
"""
from __future__ import annotations

import base64
import collections
import datetime as dt
import functools
import hashlib
import http.client
import json
import logging
import logging.handlers
import os
import queue
import random
import re
import socket
import sqlite3
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- ajustes
REGLAS = 6                 # súbelo si cambias las reglas: el bot archiva los datos y empieza de cero
CAPITAL = 200.0            # USD ficticios de cada cartera
MODELO = 2                 # versión de costes y ejecución: cada venta se guarda con la suya, para no mezclarlas
IMPORTES = {"media": 15.0, "alta": 20.0}   # USD que propone la IA; mandan los límites de abajo
SIN_IA = 15.0              # USD que propone la cartera sin IA; ídem
APAGADAS = ("nuevas",)     # estrategias que se observan y se miden, pero no compran. Nuevas: 2 de 16 ganadas
ESPERA_REENTRADA = 60      # minutos sin recomprar la misma moneda

# Límites de riesgo. Se cambian en ajustes.json, sin tocar el código; AJUSTABLES dice entre qué valores.
RIESGO_OPERACION = 0.025   # parte del saldo que se puede perder en una compra, suponiendo que se pierde ENTERA
PARTE_DEL_POOL = 0.005     # ni más del 0,5% de la reserva de SOL o USDC del mercado
EXPOSICION = 0.10          # parte del saldo metida a la vez entre todas
MAX_POSICIONES = 4         # abiertas a la vez, entre todas las estrategias
MAX_POR_ESTRATEGIA = 4
MAX_POR_CREADOR = 1        # y del mismo creador
TOPE_PERDIDA = 0.05        # al perder un 5% en el día, no compra más hasta mañana (0: sin tope)
TOPE_SEMANA = 0.10         # al perder un 10% en la semana, no compra más hasta el lunes (0: sin tope)
RACHA = 6                  # tras 6 pérdidas seguidas (0: sin pausa)...
PAUSA_RACHA = 120          # ...minutos sin comprar
TOPE_GANANCIA = 0.15       # al ganar un 15% en el día, vende todo y para hasta mañana (0: sin tope)
APAGADO = 0.30             # si pierde el 30% del capital inicial, deja de comprar para siempre
AJUSTABLES = {"RIESGO_OPERACION": (0.001, 0.10), "PARTE_DEL_POOL": (0.0005, 0.02), "EXPOSICION": (0.005, 0.50),
              "MAX_POSICIONES": (1, 12), "MAX_POR_ESTRATEGIA": (1, 10), "MAX_POR_CREADOR": (1, 3),
              "TOPE_PERDIDA": (0, 0.20), "TOPE_SEMANA": (0, 0.40), "RACHA": (0, 20), "PAUSA_RACHA": (10, 1440),
              "TOPE_GANANCIA": (0, 1.0), "APAGADO": (0.05, 0.60)}

# La IA de la cartera "con"
MODELO_IA = "gpt-6-luna"   # más capaz y 10 veces más caro: "gpt-6.1-terra"
PRECIOS_IA = {"gpt-6-luna": (0.10, 0.50), "gpt-6.1-terra": (1.0, 5.0), "gpt-6.2-sol": (2.0, 10.0)}  # USD por millón
GASTO_IA_DIA = 0.20        # USD; al llegar, no pregunta más hasta mañana: ni compra, y vende con las reglas
GASTO_COMPRAS = 0.15       # de ahí, lo que puede gastar en decidir compras; el resto queda para las ventas
ESPERA_IA = 10             # minutos hasta volver a preguntar por una moneda que descartó
ESFUERZO_IA = "low"        # cuánto piensa antes de contestar: más es más lento, y aquí el precio no espera
CADUCA_IA = 30             # segundos: si responde más tarde, la señal ya no vale
EJEMPLOS_IA = 30           # resultados anteriores que se le enseñan
# Ventas: segundos entre consultas por cada posición; los mismos si el precio se ha movido; cuánto es moverse
REVISAR_IA = {"tend": (120, 20, 0.06), "curva": (30, 8, 0.08)}
CADUCA_PLAN = 4            # una orden de la IA sin renovar vale este número de consultas; después, las reglas
AGUANTE_IA = 2             # puede aguantar una moneda este número de veces el tiempo máximo de las reglas
OBJETIVOS_IA = (0.25, 0.45, 0.6, 1.0)   # subidas entre las que elige al comprar: es ella quien decide cuándo vender
SOMBRA = 15.0              # USD de la compra imaginaria de cada moneda consultada

# Costes: a propósito, no optimistas
COMISION = 0.0125          # por compra y por venta: la de la curva. En PumpSwap va de 1,25% a 0,30% según el valor
                           # de la moneda; se cobra siempre la más cara (pump.fun/docs/fees, 28-12-2026)
FALLIDAS = 0.10            # SUPUESTO: una de cada diez transacciones falla y también paga la red
RED = 0.05 * (1 + FALLIDAS)   # SUPUESTO: USD por transacción (comisión de red + prioridad)
MAX_SUBIDA_ESPERA = 0.15   # cancela la compra si ya subió esto antes de ejecutarse
CASTIGO_MIGRACION = 0.10   # pérdida extra si la moneda migra de mercado con posición abierta

# stop: caída desde la entrada. trailing: tras ganar "trailing_desde", vende si cae
# "trailing" desde el máximo. sin_datos: segundos sin precio para darla por perdida.
FUENTES = {
    "curva": dict(liq_min=0, slippage=0.02, stop=0.20, trailing_desde=0.30, trailing=0.25,
                  max_min=15, sin_datos=120, asegurar_desde=0.20, asegurar=0.10, objetivo=0.25),
    "tend": dict(liq_min=20_000, slippage=0.01, stop=0.15, trailing_desde=0.30, trailing=0.20,
                 max_min=120, sin_datos=300, asegurar_desde=0.20, asegurar=0.07, objetivo=0.45,
                 pozo=dict(rebote=-0.05, emergencia=0.35, minutos=60)),
}
# pozo: al caer hasta el stop no vende. Espera a que rebote hasta "rebote", como mucho "minutos", y si sigue cayendo hasta
# "emergencia" vende. Solo en tendencia: en los precios guardados el 28-12-2026 rebotaron 5 de 6 monedas. En las recién
# creadas daba lo mismo de media y con peores pérdidas (EZTRADING se fue a -60%). Son pocos casos: es una prueba.
ESTRATEGIAS = {"tendencia": "tend", "nuevas": "curva", "paciente": "curva", "amplio": "curva"}  # y su fuente

# Filtro de las recién creadas
DEV_MAX = 0.04             # veto si el creador compra más del 4% del total al lanzarla
CREADOR_MAX = 1            # veto si el creador ha lanzado más de esto en la última semana, que hayamos visto
VENTANA = 90               # segundos observándola antes de decidir ("nuevas" y "amplio")
VENTANA_LARGA = 300        # y para "paciente"
SOL_MIN, SOL_MAX = 3, 50   # SOL que debe haber metido la gente al decidir
SOL_AMPLIO = 1             # de aquí a SOL_MIN, la compra es de "amplio"
CRECE_MIN = 0.05           # debe seguir entrando dinero: +5% en los últimos 30 s
DESINFLE_MAX = 0.15        # veto si ya cayó más de un 15% desde su máximo
TOP10_MAX = 0.25           # veto si las 10 mayores carteras tienen más del 25%
TOP10_IA = 0.35            # en la cartera con IA, del 25% al 35% lo decide ella, avisada; con más, veto
IGUALES_MAX = 0.30         # veto si carteras casi iguales suman más del 30%: suelen ser de una sola persona
REPARTO_VIEJO = 0.05       # el reparto se da por viejo si no cuadra con la blockchain en más de un 5% del total
DATO_CADUCADO = 30         # segundos: con precios más viejos no se compra
VIGILADAS_MAX = 85
SEGUIDAS_MAX = 1500

# Filtro de tendencia
VOL_H1_MIN = 40_000
EDAD_MIN, EDAD_MAX = 15, 30 * 24 * 60   # minutos (hasta las 17:00 del 28-12-2026, como mucho 24 horas)
M5_MIN, M5_MAX = 3, 40             # % de subida en 5 min
RATIO_COMPRAS = 1.2                # compras/ventas en 1 h
RATIO_MAX = 5                      # con más, huele a compras falsas o a que no dejan vender
TXNS_M5_MIN = 30

CICLO_NUEVA, CICLO_TEND, CICLO_SEGUIR, DESCUBRIR_CADA = 2, 10, 30, 12   # segundos
# Listas de GeckoTerminal con lo que más se mueve en Solana: (en cuánto tiempo, página de 20). Una cada 12 s: gasta la
# mitad de las 10 consultas por minuto que deja hacer gratis
LISTAS = (("1h", 1), ("5m", 1), ("6h", 1), ("1h", 2), ("24h", 1), ("5m", 2), ("6h", 2), ("1h", 3), ("24h", 2))
TENDENCIAS_MAX = 400
# Segundos que tarda en volver a mirarse una moneda que no pasa los filtros: así caben muchas más sin saturar a DexScreener
REPOSO = {"sin precio": 300, "no se paga con SOL ni con dólares": 3600, "muy vieja": 3600, "muy nueva": 60,
          "poca liquidez": 120, "poco volumen": 60}

# Criterio para tomarse en serio un resultado
DIAS_MINIMOS, OPS_MINIMAS = 56, 300

# ---------------------------------------------------------------- registro
_registro = logging.getLogger("bot_papel")
_registro.setLevel(logging.DEBUG)
_registro.propagate = False
LOGS = ("operaciones", *ESTRATEGIAS, "filtro", "rechazadas")


def abrir_registro(archivos=None):
    """archivos: {"sin": ruta, "con": ruta}. Cada cartera tiene los suyos; lo común sale en los dos.
    Pantalla: decisiones. Archivos: decisiones y detalle técnico (rotan: máximo unos 130 MB por cartera)."""
    for h in list(_registro.handlers):
        _registro.removeHandler(h)
        h.close()
    pantalla = logging.StreamHandler(sys.stdout)
    pantalla.setLevel(logging.INFO)
    pantalla.setFormatter(logging.Formatter("%(asctime)s %(quien)s%(message)s", "%H:%M:%S"))
    _registro.addHandler(pantalla)
    for cartera, archivo in (archivos or {}).items():
        carpeta = os.path.join(os.path.dirname(archivo), "logs")
        os.makedirs(carpeta, exist_ok=True)
        for nombre in (None, *LOGS):
            ruta = os.path.join(carpeta, nombre + ".log") if nombre else archivo
            h = logging.handlers.RotatingFileHandler(ruta, maxBytes=5_000_000 if nombre else 10_000_000,
                                                     backupCount=1 if nombre else 5, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
            h.addFilter(lambda r, k=cartera, n=nombre: getattr(r, "cartera", None) in (None, k)
                        and (not n or n in getattr(r, "destinos", ())))
            _registro.addHandler(h)


def log(agente, texto, marca="", solo_archivo=False, quien=None):
    """marca: la estrategia, "filtro", "rechazadas" o "cartera". Decide en qué registro sale, además del general.
    quien: "sin" o "con" si es cosa de una de las dos carteras."""
    destinos = {marca} | ({"operaciones"} if agente == "EJECUTOR" or marca == "cartera" else set())
    _registro.log(logging.DEBUG if solo_archivo else logging.INFO, "[%-8s] %s%s",
                  agente, "[%s] " % marca if marca else "", texto,
                  extra={"destinos": destinos, "cartera": quien, "quien": "%s IA · " % quien if quien else ""})


# ---------------------------------------------------------------- red
GECKO, DEXS = "api.geckoterminal.com", "api.dexscreener.com"
RPC, PORTAL = "api.mainnet-beta.solana.com", "pumpportal.fun"
RPC_RESPALDO = "solana-rpc.publicnode.com"  # público y sin clave; solo si falla el oficial
OPENAI, RUGCHECK = "api.openai.com", "api.rugcheck.xyz"
HOSTS = {GECKO, DEXS, RPC, RPC_RESPALDO, PORTAL, OPENAI, RUGCHECK}
BASE58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
MONEDAS_BASE = {
    SOL, USDC,
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
}
EXTENSIONES_PELIGROSAS = {
    "permanentDelegate", "transferFeeConfig", "transferHook",
    "nonTransferable", "defaultAccountState", "pausableConfig",
}
PROGRAMAS_TOKEN = {"TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"}
PROGRAMA_CUENTAS = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
PROGRAMA_PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PROGRAMA_PUMPSWAP = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
MARCA_CURVA = bytes([23, 183, 248, 55, 96, 216, 172, 96])
MARCA_POOL = bytes([241, 154, 109, 4, 17, 177, 109, 188])
SUMINISTRO = 1e9
ERRORES = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError)


class SinRedirecciones(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_abridor = urllib.request.build_opener(SinRedirecciones)


class Descanso(OSError):
    """Ese servicio ha fallado hace un momento: se le deja respirar antes de volver a pedirle nada."""


_descansos = {}  # host: [hasta cuándo, fallos seguidos]


def anotar_fallo(host, e, ahora):
    """Espera creciente ante saturación o caída (1, 2, 4... hasta 60 s). Un 400 o un 404 es cosa de esa petición."""
    codigo = getattr(e, "code", None)
    if codigo and codigo != 429 and codigo < 500:
        return
    x = _descansos.setdefault(host, [0.0, 0])
    x[1] += 1
    pide = num((getattr(e, "headers", None) or {}).get("Retry-After"), 0) or 0
    x[0] = ahora + min(60.0, max(pide, 2.0 ** (x[1] - 1))) if codigo == 429 or x[1] > 2 else 0.0


def pedir(url, cuerpo=None, clave=None, espera=6, anota=True):
    """anota=False: un fallo de esta petición no hace descansar a todo el servicio."""
    partes = urllib.parse.urlsplit(url)
    if partes.scheme != "https" or partes.hostname not in HOSTS:
        raise ValueError("Host no permitido: %s" % partes.hostname)
    host, ahora = partes.hostname, time.time()
    if anota and ahora < _descansos.get(host, (0.0,))[0]:
        raise Descanso("%s descansa %.0f s tras fallar" % (host, _descansos[host][0] - ahora))
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    cab = {"Accept": "application/json", "User-Agent": "bot-papel/1.0"}
    if datos:
        cab["Content-Type"] = "application/json"
    if clave:
        if partes.hostname != OPENAI:
            raise ValueError("la clave solo se manda a %s" % OPENAI)
        cab["Authorization"] = "Bearer " + clave
    try:
        with _abridor.open(urllib.request.Request(url, datos, cab), timeout=espera) as r:
            leido = json.loads(r.read(5_000_000))
    except http.client.HTTPException as e:
        if anota:
            anotar_fallo(host, e, ahora)
        raise OSError("respuesta cortada: %r" % e) from e
    except OSError as e:
        if anota:
            anotar_fallo(host, e, ahora)
        raise
    if anota:
        _descansos.pop(host, None)
    return leido


def rpc(metodo, *params):
    """Pregunta a la blockchain. Si el servidor oficial falla, prueba con el de respaldo."""
    fallo = None
    for host in (RPC, RPC_RESPALDO):
        try:
            r = pedir("https://" + host, {"jsonrpc": "2.0", "id": 1, "method": metodo, "params": list(params)})
            if "result" in r:
                return r["result"]
            fallo = fallo or ValueError("RPC: %s" % limpiar(r.get("error"), 120))
        except (OSError, ValueError) as e:
            fallo = fallo or e
    raise fallo


def num(x, defecto=None):
    try:
        v = float(x)
        return v if v == v and abs(v) != float("inf") else defecto
    except (TypeError, ValueError):
        return defecto


def limpiar(texto, largo=12):
    """Los nombres de tokens los escribe cualquiera: fuera caracteres de control."""
    return "".join(c for c in str(texto or "?") if c.isprintable())[:largo] or "?"


# Direcciones de Solana: se calculan aquí, sin fiarse de lo que diga ninguna web
LETRAS = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
P25519 = 2 ** 255 - 19
D25519 = -121665 * pow(121666, P25519 - 2, P25519) % P25519


def a_bytes(direccion):
    n = 0
    for c in direccion:
        n = n * 58 + LETRAS.index(c)
    if n >= 1 << 256:
        raise ValueError("dirección no válida")
    return n.to_bytes(32, "big")


def a_texto(b):
    n, t = int.from_bytes(b, "big"), ""
    while n:
        n, i = divmod(n, 58)
        t = LETRAS[i] + t
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + t


def derivar(programa, *semillas):
    """Dirección que pertenece a un programa (PDA): la primera que no es una clave ed25519."""
    for i in range(255, -1, -1):
        h = hashlib.sha256(b"".join(semillas) + bytes([i]) + a_bytes(programa) + b"ProgramDerivedAddress").digest()
        y = int.from_bytes(h, "little") & (2 ** 255 - 1)
        x2 = (y * y - 1) * pow(D25519 * y * y + 1, P25519 - 2, P25519) % P25519
        if x2 and pow(x2, (P25519 - 1) // 2, P25519) != 1:
            return a_texto(h)
    raise ValueError("sin dirección")


def curva_de(mint):
    return derivar(PROGRAMA_PUMP, b"bonding-curve", a_bytes(mint))


def cuentas_de(propietario, mint):
    """Direcciones donde ese propietario guarda esa moneda, con cada uno de los dos programas de tokens."""
    return {derivar(PROGRAMA_CUENTAS, a_bytes(propietario), a_bytes(p), a_bytes(mint)) for p in PROGRAMAS_TOKEN}


def mercado_oficial(mint, quote):
    """Mercado que crea Pump.fun al migrar. Quema los derechos sobre la liquidez:
    nadie puede retirarla. En cualquier otro mercado, quien la puso puede llevársela."""
    autoridad = a_bytes(derivar(PROGRAMA_PUMP, b"pool-authority", a_bytes(mint)))
    return derivar(PROGRAMA_PUMPSWAP, b"pool", bytes(2), autoridad, a_bytes(mint), a_bytes(quote))


class WebSocket:
    """Cliente mínimo (RFC 6455) de solo texto, para no depender de paquetes externos."""

    def __init__(self, s, host, ruta):
        self.s, self.buf = s, b""
        clave = base64.b64encode(os.urandom(16)).decode()
        s.sendall(("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n"
                   "User-Agent: bot-papel/1.0\r\n\r\n" % (ruta, host, clave)).encode())
        while b"\r\n\r\n" not in self.buf:
            if len(self.buf) > 65536:
                raise OSError("cabecera demasiado larga")
            self._leer()
        cab, self.buf = self.buf.split(b"\r\n\r\n", 1)
        lineas = cab.decode("latin-1").split("\r\n")
        cabs = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lineas[1:])}
        firma = hashlib.sha1((clave + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        if lineas[0].split(" ")[1:2] != ["101"] or \
                cabs.get("sec-websocket-accept") != base64.b64encode(firma).decode():
            raise OSError("conexión rechazada: %s" % limpiar(lineas[0], 60))

    def _leer(self):
        trozo = self.s.recv(65536)
        if not trozo:
            raise OSError("conexión cerrada")
        self.buf += trozo

    def _tomar(self, n):
        while len(self.buf) < n:
            self._leer()
        r, self.buf = self.buf[:n], self.buf[n:]
        return r

    def enviar(self, datos, tipo=1):
        largo, mascara = len(datos), os.urandom(4)
        cab = bytes([0x80 | tipo]) + (bytes([0x80 | largo]) if largo < 126
                                      else bytes([0xFE]) + struct.pack(">H", largo))
        self.s.sendall(cab + mascara + bytes(b ^ mascara[i % 4] for i, b in enumerate(datos)))

    def recibir(self):
        mensaje = b""
        while True:
            a, b = self._tomar(2)
            fin, tipo, largo = a & 0x80, a & 0x0F, b & 0x7F
            if largo == 126:
                largo = struct.unpack(">H", self._tomar(2))[0]
            elif largo == 127:
                largo = struct.unpack(">Q", self._tomar(8))[0]
            if b & 0x80 or largo + len(mensaje) > 1_000_000:
                raise OSError("mensaje no válido")
            datos = self._tomar(largo)
            if tipo == 8:
                raise OSError("el servidor cerró la conexión")
            if tipo == 9:
                self.enviar(datos[:125], 10)
            elif tipo in (0, 1):
                mensaje += datos
                if fin:
                    return mensaje.decode("utf-8", "replace")


def conectar_portal():
    s = socket.create_connection((PORTAL, 443), timeout=90)
    try:
        s = ssl.create_default_context().wrap_socket(s, server_hostname=PORTAL)
        ws = WebSocket(s, PORTAL, "/api/data")
        ws.enviar(b'{"method":"subscribeNewToken"}')
        return ws
    except BaseException:
        s.close()
        raise


def leer_lanzamiento(m):
    """Mensaje de PumpPortal -> datos de la moneda, o None si no es un lanzamiento usable."""
    if not isinstance(m, dict) or m.get("txType") != "create" or m.get("pool", "pump") != "pump":
        return None
    mint, creador = str(m.get("mint") or ""), str(m.get("traderPublicKey") or "")
    if not BASE58.match(mint) or not BASE58.match(creador):
        return None
    try:
        curva = curva_de(mint)
    except ValueError:
        return None
    return {"mint": mint, "curva": curva, "creador": creador, "simbolo": limpiar(m.get("symbol")),
            "dev": num(m.get("initialBuy"), 0) / SUMINISTRO}


def escuchar(cola):
    """Hilo aparte: mete en la cola cada moneda nueva en cuanto se crea."""
    espera = 5
    while True:
        ws = None
        try:
            ws = conectar_portal()
            log("SCOUT", "conectado: escuchando monedas nuevas en vivo")
            while True:
                x = leer_lanzamiento(json.loads(ws.recibir()))
                if x:
                    espera = 5
                    cola.put(x)
        except ERRORES as e:
            log("SCOUT", "se cortó el aviso de monedas nuevas (%s); reintento en %d s" % (e, espera))
            ayuda_ssl(e)
        finally:
            if ws:
                ws.s.close()
        time.sleep(espera)
        espera = min(espera * 2, 600)


def leer_curva(cuenta, sol_usd):
    """Cuenta de la curva de Pump.fun -> datos de precio. Si no sabemos valorarla, {"rara": motivo}."""
    if not cuenta:
        return None
    b = base64.b64decode(cuenta["data"][0])
    if cuenta["owner"] != PROGRAMA_PUMP or len(b) < 49 or b[:8] != MARCA_CURVA:
        return {"rara": "formato desconocido"}
    b = b.ljust(115, b"\0")  # las cuentas antiguas son más cortas: lo que falta vale 0
    v_tok, v_quote, _, r_quote, _ = struct.unpack("<5Q", b[8:48])
    migrada, mayhem, quote = b[48] != 0, b[81] != 0, b[83:115]
    if mayhem:
        return {"rara": "modo Mayhem"}
    if quote == bytes(32) or quote == a_bytes(SOL):
        usd = sol_usd / 1e9
    elif quote == a_bytes(USDC):
        usd = 1 / 1e6
    else:
        return {"rara": "se paga con otra memecoin"}
    if not migrada and (not v_tok or not v_quote):
        return {"rara": "sin reservas"}
    return {"precio": v_quote * usd / (v_tok / 1e6) if v_tok else 0.0,
            "liq": 2 * v_quote * usd, "sol": r_quote * usd / sol_usd, "migrada": migrada,
            "vendidos": max(0.0, 1.073 - v_tok / 1e15)}  # parte del total que ya tiene la gente (la curva empieza en 1.073 M)


def leer_curvas(curvas, sol_usd):
    datos, consultadas = {}, set()
    for i in range(0, len(curvas), 100):
        grupo = curvas[i:i + 100]
        try:
            cuentas = rpc("getMultipleAccounts", grupo, {"encoding": "base64", "commitment": "confirmed"})["value"]
            if len(cuentas) != len(grupo):
                raise ValueError("respuesta incompleta")
        except ERRORES as e:
            log("ANALISTA", "fallo leyendo la blockchain (%s)" % e)
            continue
        consultadas.update(grupo)
        for curva, cuenta in zip(grupo, cuentas):
            try:
                d = leer_curva(cuenta, sol_usd)
            except (*ERRORES, struct.error) as e:
                d = {"rara": "ilegible (%r)" % e}
            if d:
                datos[curva] = dict(d, pool=curva)
    return datos, consultadas


def leer_pool(cuenta):
    """Cuenta de un mercado PumpSwap -> (bóveda de la moneda, bóveda de SOL o USDC, con qué se paga, reserva virtual)."""
    if not cuenta or cuenta["owner"] != PROGRAMA_PUMPSWAP:
        return None
    b = base64.b64decode(cuenta["data"][0])
    if len(b) < 211 or b[:8] != MARCA_POOL:
        return None
    b = b.ljust(261, b"\0")  # a los mercados antiguos les faltan los últimos campos: valen 0
    quote = a_texto(b[75:107])
    if quote not in (SOL, USDC) or b[243]:
        return None
    return a_texto(b[139:171]), a_texto(b[171:203]), quote, int.from_bytes(b[245:261], "little", signed=True)


def saldo_de(cuenta):
    """Unidades que hay en una cuenta de tokens."""
    if not cuenta or cuenta["owner"] not in PROGRAMAS_TOKEN:
        return None
    b = base64.b64decode(cuenta["data"][0])
    return int.from_bytes(b[64:72], "little") if len(b) >= 72 else None


_bovedas = {}  # mercado: (bóveda de la moneda, bóveda de SOL o USDC)


def leer_mercados(pools, sol_usd):
    """{mercado: {"precio", "liq"}} con las reservas del momento, leídas de la blockchain en una sola foto.
    Precio = reserva efectiva de SOL / reserva de la moneda; la efectiva incluye la virtual, que puede ser negativa
    (documentación de PumpSwap). Los que no sean de PumpSwap no salen: para esos queda DexScreener."""
    r, op = {}, {"encoding": "base64", "commitment": "confirmed"}
    nuevos = [p for p in pools if p not in _bovedas]
    for i in range(0, len(nuevos), 100):
        for p, cuenta in zip(nuevos[i:i + 100], rpc("getMultipleAccounts", nuevos[i:i + 100], op)["value"]):
            x = leer_pool(cuenta)
            _bovedas[p] = x and x[:2]
    pools = [p for p in pools if _bovedas.get(p)]
    for i in range(0, len(pools), 33):
        grupo = pools[i:i + 33]
        cuentas = rpc("getMultipleAccounts", [k for p in grupo for k in (p, *_bovedas[p])], op)["value"]
        if len(cuentas) != 3 * len(grupo):
            raise ValueError("respuesta incompleta")
        for j, p in enumerate(grupo):
            x, moneda, dinero = leer_pool(cuentas[3 * j]), saldo_de(cuentas[3 * j + 1]), saldo_de(cuentas[3 * j + 2])
            if not x or not moneda or dinero is None or dinero + x[3] <= 0:
                continue
            usd = (dinero + x[3]) * (sol_usd / 1e9 if x[2] == SOL else 1 / 1e6)
            r[p] = {"precio": usd / (moneda / 1e6), "liq": 2 * usd}  # las monedas de Pump.fun tienen 6 decimales
    return r


def descubrir(tiempo, pagina):
    r = pedir("https://%s/api/v2/networks/solana/trending_pools?page=%d&duration=%s" % (GECKO, pagina, tiempo))
    pools = [(p.get("attributes") or {}).get("address", "") for p in r.get("data") or []]
    return [p for p in pools if BASE58.match(p or "")]


def leer_par(p, ahora):
    """Convierte un par de DexScreener al formato del bot, o None si no es usable."""
    base, quote = p.get("baseToken") or {}, p.get("quoteToken") or {}
    precio, liq = num(p.get("priceUsd")), num((p.get("liquidity") or {}).get("usd"))
    mint, pool = base.get("address") or "", p.get("pairAddress") or ""
    if not precio or precio <= 0 or liq is None or not BASE58.match(mint) or not BASE58.match(pool):
        return None
    tx = p.get("txns") or {}
    h1, m5 = tx.get("h1") or {}, tx.get("m5") or {}
    creado = num(p.get("pairCreatedAt"))
    return {
        "pool": pool, "mint": mint, "simbolo": limpiar(base.get("symbol")),
        "quote": quote.get("address"), "precio": precio, "liq": liq,
        "edad": (ahora - creado / 1000) / 60 if creado else None,
        "vol_h1": num((p.get("volume") or {}).get("h1"), 0),
        "m5": num((p.get("priceChange") or {}).get("m5"), 0),
        "compras_h1": num(h1.get("buys"), 0), "ventas_h1": num(h1.get("sells"), 0),
        "txns_m5": num(m5.get("buys"), 0) + num(m5.get("sells"), 0),
        "rasgos": {
            "cambio_pct": {k: num((p.get("priceChange") or {}).get(k)) for k in ("m5", "h1", "h6", "h24")},
            "volumen_usd": {k: num((p.get("volume") or {}).get(k)) for k in ("m5", "h1", "h6")},
            "compras_ventas": {k: [num((tx.get(k) or {}).get(z), 0) for z in ("buys", "sells")] for k in ("m5", "h1", "h6")},
            "ritmo_5min_vs_hora_pct": round(1200 * num((p.get("volume") or {}).get("m5"), 0) / max(1, num((p.get("volume") or {}).get("h1"), 0))),
            "liquidez_usd": round(liq), "capitalizacion_usd": num(p.get("marketCap")),
            "edad_horas": round((ahora - creado / 1000) / 3600, 1) if creado else None},
    }


def par_de_sol():
    """Par más líquido de SOL: da su precio en USD y sirve de testigo de que la API funciona."""
    r = pedir("https://%s/tokens/v1/solana/%s" % (DEXS, SOL))
    pares = [leer_par(p, time.time()) for p in (r if isinstance(r, list) else r.get("pairs") or [])]
    pares = [p for p in pares if p and p["mint"] == SOL and p["quote"] in MONEDAS_BASE]
    if not pares:
        raise ValueError("no encuentro el precio de SOL")
    mejor = max(pares, key=lambda p: p["liq"])
    return mejor["pool"], mejor["precio"]


def precios(pools, testigo, ahora):
    """Devuelve ({pool: datos}, {pools de los que hubo respuesta válida})."""
    datos, consultados = {}, set()
    pools = [p for p in pools if p != testigo]
    for i in range(0, max(1, len(pools)), 29):
        grupo = pools[i:i + 29]
        try:
            pares = pedir("https://%s/latest/dex/pairs/solana/%s"
                          % (DEXS, ",".join(grupo + [testigo]))).get("pairs") or []
        except ERRORES as e:
            log("ANALISTA", "fallo leyendo precios (%s)" % e)
            continue
        if not pares:
            continue  # ni siquiera el testigo: falla la API, no las monedas
        consultados.update(grupo + [testigo])
        for p in pares:
            try:
                d = leer_par(p, ahora)
            except ERRORES:
                continue
            if d and (d["pool"] in grupo or d["pool"] == testigo):
                datos[d["pool"]] = d
    return datos, consultados


_mints = {}


def mint_seguro(mint):
    """True si nadie puede acuñar, congelar ni bloquear la venta. Ante la duda, False."""
    if mint not in _mints:
        try:
            info = rpc("getAccountInfo", mint, {"encoding": "jsonParsed"})["value"]["data"]["parsed"]["info"]
            ext = {e.get("extension") for e in info.get("extensions") or []}
            _mints[mint] = (info["mintAuthority"] is None and info["freezeAuthority"] is None
                            and not ext & EXTENSIONES_PELIGROSAS)
        except ERRORES:
            return False  # no se guarda: se reintenta en la próxima señal
    return _mints[mint]


def medir_reparto(pct):
    """De los porcentajes de las mayores carteras, lo que importa. Muchas grandes con casi lo mismo suelen ser de una persona."""
    iguales = max(([q for q in pct if tope / 1.35 <= q <= tope] for tope in pct if tope >= 1), key=len, default=[])
    return {"diez_mayores_pct": round(sum(pct[:10]), 1), "carteras_casi_iguales": len(iguales), "suman_las_iguales_pct": round(sum(iguales), 1)}


_repartos, _pausa_reparto = {}, [0.0]


def reparto_en_cadena(mint, mercado):
    """El reparto de ahora mismo, según la blockchain y sin contar lo que hay en el mercado. None si no hay dato.
    El servidor oficial rechaza siempre esta consulta (33 de 33 veces en los registros): se le pide al de respaldo."""
    ahora, x = time.time(), _repartos.get(mint)
    if x and ahora < x[0]:
        return x[1]
    if ahora < _pausa_reparto[0]:
        return None
    v = None
    try:
        r = pedir("https://" + RPC_RESPALDO, {"jsonrpc": "2.0", "id": 1, "method": "getTokenLargestAccounts",
                                             "params": [mint]}, espera=4, anota=False)
        aparte = cuentas_de(mercado, mint)
        v = medir_reparto(sorted((100 * num(a.get("uiAmount"), 0) / SUMINISTRO for a in r["result"]["value"]
                                  if a.get("address") not in aparte), reverse=True))
    except ERRORES as e:
        if not isinstance(e, urllib.error.HTTPError):  # se cuelga o no hay red: que no pare el bot con cada moneda
            _pausa_reparto[0] = ahora + 60
    _repartos[mint] = (ahora + (60 if v is None else 120), v)
    return v


_antecedentes, _pausa_rugcheck = {}, [0.0]

# Lista negra: monedas y creadores con aviso de peligro. No se borra nunca, porque el aviso de RugCheck va y viene:
# el 28-12-2026 TROLLCLAWD salió vetada a las 13:43 y limpia a las 14:07, y el bot la compró.
_peligrosos = {}
CREADORES_CONOCIDOS = {"4MUizXRtKDg2cNaLnVX4pfWaqhcMiYqh4BW7Gsggjzhe": "su creador ya ha hecho estafas"}  # RUSHMINE y TROLLCLAWD


def anotar_peligro(direccion, motivo):
    """En memoria; el laboratorio lo pasa a disco en cada vuelta."""
    if direccion not in _peligrosos:
        _peligrosos[direccion] = motivo


def en_lista_negra(*direcciones):
    return next((CREADORES_CONOCIDOS.get(d) or _peligrosos.get(d) for d in direcciones if d in CREADORES_CONOCIDOS or d in _peligrosos), None)


def antecedentes(mint):
    """Lo que sabe RugCheck: {"peligro": motivo o None, "reparto": quién tiene la moneda}. None si no hay dato."""
    ahora, x = time.time(), _antecedentes.get(mint)
    if x and ahora < x[0]:
        return x[1]
    if ahora < _pausa_rugcheck[0]:
        return x and x[1]
    try:
        r = pedir("https://%s/v1/tokens/%s/report" % (RUGCHECK, mint), espera=5)
        avisos = [limpiar(a.get("name"), 60) for a in r.get("risks") or [] if a.get("level") == "danger"]
        peligro = ("ya está marcada como estafa" if r.get("rugged") is True
                   else "su creador ya ha hecho estafas" if any("history of rugged" in a for a in avisos)
                   else "aviso de RugCheck: " + avisos[0] if avisos else None)
        aparte = {k for k, v in (r.get("knownAccounts") or {}).items() if v.get("type") in ("AMM", "LOCKER")}
        pct = sorted((num(h.get("pct"), 0) for h in r.get("topHolders") or []
                      if h.get("owner") not in aparte and h.get("address") not in aparte), reverse=True)[:20]
        total = num((r.get("token") or {}).get("supply"), 0)
        creador = limpiar(r.get("creator"), 44)
        if peligro:
            anotar_peligro(mint, peligro)
            if "estafa" in peligro and BASE58.match(creador):
                anotar_peligro(creador, "su creador ya ha hecho estafas")
        v = {"peligro": peligro or en_lista_negra(mint, creador), "reparto": {
            "monedas_del_creador": len(r.get("creatorTokens") or []),
            **medir_reparto(pct), "titulares": num(r.get("totalHolders")),
            "creador_pct": round(100 * num(r.get("creatorBalance"), 0) / total, 1) if total else None},
            "creador": creador,
            "en_mercado": sum(num(h.get("pct"), 0) for h in r.get("topHolders") or []
                              if h.get("owner") in aparte or h.get("address") in aparte) / 100}
    except ERRORES as e:
        if getattr(e, "code", None) in (400, 404):  # esta moneda no la conoce: las demás, sí
            _antecedentes[mint] = (ahora + 300, x and x[1])
        else:
            _pausa_rugcheck[0] = ahora + 60
            log("RIESGO", "fallo de RugCheck (%s): sin sus antecedentes no compro en tendencia" % limpiar(e, 80), "tendencia")
        return x and x[1]
    _antecedentes[mint] = (ahora + 1800, v)
    return v


def reparto_malo(reparto):
    """Motivo si unas pocas manos pueden hundir el precio vendiendo de golpe."""
    if reparto["carteras_casi_iguales"] >= 5 and reparto["suman_las_iguales_pct"] > 100 * IGUALES_MAX:
        return "carteras gemelas: %d juntan el %.0f%%" % (reparto["carteras_casi_iguales"], reparto["suman_las_iguales_pct"])
    if reparto["diez_mayores_pct"] > 100 * TOP10_MAX:
        return "pocas manos: las 10 mayores tienen el %.0f%%" % reparto["diez_mayores_pct"]
    return None


def lo_decide_la_ia(d, motivo):
    """True si el veto es solo por concentración y no pasa de TOP10_IA. Las carteras gemelas y lo demás siguen vetados."""
    return motivo.startswith("pocas manos") and d["rasgos"]["reparto"]["diez_mayores_pct"] <= 100 * TOP10_IA


def riesgo(d):
    """Motivo para no comprar, o None si se puede. Si falta un dato crítico, no se compra."""
    if "quote" in d:
        try:
            oficial = d["pool"] == mercado_oficial(d["mint"], d["quote"])
        except ValueError:
            oficial = False
        if not oficial:
            return "pueden retirar la liquidez"
    if not mint_seguro(d["mint"]):
        return "contrato no seguro o sin verificar"
    x = antecedentes(d["mint"])
    if not x:
        return "sin dato: RugCheck no la conoce"
    d["creador"] = x["creador"]
    if x["peligro"]:
        return x["peligro"]
    reparto = reparto_en_cadena(d["mint"], d["pool"])
    if not reparto:
        reparto = x["reparto"]
        if "quote" not in d:  # en la curva cambia cada segundo: el de RugCheck solo vale si cuadra con la blockchain
            fuera = d.get("vendidos")
            if fuera is None or abs((1 - x["en_mercado"]) - fuera) > REPARTO_VIEJO:
                return "sin dato: el reparto de RugCheck es viejo"
    d.setdefault("rasgos", {})["reparto"] = dict(x["reparto"], **reparto)
    return reparto_malo(reparto)


# ---------------------------------------------------------------- filtros de sí o no
class Portero:
    """Vigila cada moneda recién creada y dice SÍ o NO, con el motivo: a los 90 segundos para
    "nuevas" y "amplio", y otra vez a los 5 minutos para "paciente"."""

    def __init__(self, seguro=mint_seguro, avisar=log, seguir=lambda *a: None, al_azar=lambda *a: None):
        self.vigiladas, self.creadores, self.simbolos = {}, {}, {}
        self.seguro, self.avisar, self.seguir, self.al_azar = seguro, avisar, seguir, al_azar
        self.vistas, self.motivos, self.db = 0, {"90s": {}, "5min": {}}, None

    def recordar(self, db, ahora):
        """Recupera los creadores y nombres ya vistos: sin esto, cada reinicio les daba otra oportunidad."""
        self.db = db
        db.execute("DELETE FROM memoria WHERE ultima < ?", (ahora - 7 * 86400,))
        for tipo, clave, veces, ultima in db.execute("SELECT * FROM memoria"):
            if tipo == "creador":
                self.creadores[clave] = veces
            elif tipo == "nombre":
                self.simbolos[clave] = ultima

    def apuntar(self, tipo, clave, veces, ahora):
        if self.db:  # se confirma junto con el resto del estado, al final de cada vuelta
            self.db.execute("INSERT OR REPLACE INTO memoria VALUES(?,?,?,?)", (tipo, clave, veces, ahora))

    def contar(self, x, motivo):
        cuenta = self.motivos[x["etapa"]]
        cuenta[motivo] = cuenta.get(motivo, 0) + 1

    def no(self, x, motivo, detalle="", agente="FILTRO", marca="filtro"):
        self.contar(x, motivo)
        self.avisar(agente, "NO  %-12s %s%s" % (x["simbolo"], motivo, detalle), marca)

    def nace(self, x, ahora):
        """Primer filtro, al instante: solo con los datos del lanzamiento."""
        self.vistas += 1
        lanzadas = self.creadores[x["creador"]] = self.creadores.get(x["creador"], 0) + 1
        simbolo = x["simbolo"].lower()
        copia = ahora - self.simbolos.get(simbolo, 0) < 86400
        self.simbolos[simbolo] = ahora
        self.apuntar("creador", x["creador"], lanzadas, ahora)
        self.apuntar("nombre", simbolo, 1, ahora)
        x = dict(x, nacida=ahora, historia=[], etapa="90s")
        veto = (("el creador acapara", " (%.0f%%)" % (x["dev"] * 100)) if x["dev"] > DEV_MAX
                else ("creador en serie", " (%d monedas)" % lanzadas) if lanzadas > CREADOR_MAX
                else ("nombre repetido hoy", "") if copia
                else ("demasiadas a la vez", "") if len(self.vigiladas) >= VIGILADAS_MAX else None)
        if veto:
            self.no(x, *veto)
            self.seguir(x, veto[0], ahora)
            return
        self.vigiladas[x["curva"]] = x
        self.avisar("FILTRO", "ok  %-12s pasa al ANALISTA, que decide a los %d s y a los %d min (%s)" % (
            x["simbolo"], VENTANA, VENTANA_LARGA // 60, x["mint"]), "filtro")

    def decidir(self, x, d, ahora, marca, minimo):
        historia = x["historia"]
        maximo = max(p for _, _, p in historia)
        antes = next((s for t, s, _ in reversed(historia) if ahora - t >= 30), historia[0][1])
        if d["migrada"] or d["sol"] > SOL_MAX:
            return "ya va tarde", " (%.0f SOL)" % d["sol"], "ANALISTA"
        if d["sol"] < minimo:
            return "no entra nadie", " (%.1f SOL)" % d["sol"], "ANALISTA"
        if d["precio"] < maximo * (1 - DESINFLE_MAX):
            return "ya se desinfla", " (-%.0f%%, %.1f SOL)" % (100 - 100 * d["precio"] / maximo, d["sol"]), "ANALISTA"
        if d["sol"] < antes * (1 + CRECE_MIN):
            return "se ha parado", " (%.1f SOL)" % d["sol"], "ANALISTA"
        if not self.seguro(x["mint"]):
            return "contrato no seguro o sin verificar", "", "RIESGO"
        d["traza"] = "%.1f SOL (hace 30 s %.1f), %.0f s de vida, creador %.1f%%" % (d["sol"], antes, ahora - x["nacida"], x["dev"] * 100)
        paso = max(1, len(historia) // 12)
        d["rasgos"] = {
            "segundos_de_vida": round(ahora - x["nacida"]), "sol_dentro": round(d["sol"], 1),
            "evolucion": [{"seg": round(t - x["nacida"]), "sol": round(sol, 1),
                           "precio_vs_ahora_pct": round(100 * (p / d["precio"] - 1), 1)} for t, sol, p in historia[::paso]],
            "creador_pct": round(x["dev"] * 100, 1)}
        return None

    def revisar(self, datos, consultadas, ahora):
        """Segundo filtro, tras observarla. Devuelve [(estrategia, datos de la moneda)] de las que son SÍ."""
        si = []
        for curva, x in list(self.vigiladas.items()):
            d, corta = datos.get(curva), x["etapa"] == "90s"
            ventana, marca = (VENTANA, "nuevas") if corta else (VENTANA_LARGA, "paciente")
            if d and "rara" in d:
                del self.vigiladas[curva]
                self.no(x, d["rara"], "", "ANALISTA", marca)
                continue
            if d:
                d.update(mint=x["mint"], simbolo=x["simbolo"])
                x["historia"].append((ahora, d["sol"], d["precio"]))
            vida = ahora - x["nacida"]
            if vida < ventana or (not d and curva not in consultadas):
                if vida > ventana * 3:
                    del self.vigiladas[curva]
                    self.no(x, "sin datos", "", "ANALISTA", marca)
                continue
            if not d or vida > ventana + 30:  # sin cuenta, o el Mac ha estado dormido o sin red
                del self.vigiladas[curva]
                self.no(x, "llegué tarde" if d else "no aparece en la blockchain", "", "ANALISTA", marca)
                continue
            if corta and SOL_AMPLIO <= d["sol"] < SOL_MIN:
                marca = "amplio"
            motivo = self.decidir(x, d, ahora, marca, SOL_AMPLIO if corta else SOL_MIN)
            if motivo:
                self.no(x, *motivo, marca)
            else:
                self.contar(x, "SÍ")
                self.avisar("ANALISTA", "SÍ  %-12s %.1f SOL y subiendo" % (x["simbolo"], d["sol"]), marca)
                si.append((marca, d))
            self.seguir(x, motivo[0] if motivo else "SÍ", ahora, d)
            self.al_azar("control 90s" if corta else "control 5min", d, ahora)
            if corta and not d["migrada"]:
                x["etapa"] = "5min"
            else:
                del self.vigiladas[curva]
        if len(self.creadores) > 200_000:
            self.creadores.clear()
            self.simbolos.clear()
        return si


def por_que_no_apta(d):
    """El primer filtro de tendencia que no pasa, o None."""
    return ("sin precio" if not d or d["edad"] is None
            else "no se paga con SOL ni con dólares" if d["quote"] not in MONEDAS_BASE or d["mint"] in MONEDAS_BASE
            else "muy vieja" if d["edad"] > EDAD_MAX else "muy nueva" if d["edad"] < EDAD_MIN
            else "poca liquidez" if d["liq"] < FUENTES["tend"]["liq_min"] else "poco volumen" if d["vol_h1"] < VOL_H1_MIN else None)


def apta(d):
    return por_que_no_apta(d) is None


def senal(d):
    return (apta(d) and M5_MIN <= d["m5"] <= M5_MAX and d["txns_m5"] >= TXNS_M5_MIN
            and RATIO_COMPRAS <= d["compras_h1"] / max(1, d["ventas_h1"]) <= RATIO_MAX)


# ---------------------------------------------------------------- simulación
def comprar_tokens(usd, precio, liq, slippage):
    """Tokens recibidos tras comisión, slippage e impacto (producto constante)."""
    q, neto = liq / 2, usd * (1 - COMISION)
    return neto * (1 - slippage) * q / (q + neto) / precio


def valor_venta(tokens, precio, liq, slippage):
    """USD que entran al vender, ya descontados todos los costes."""
    v, q = tokens * precio, liq / 2
    if v <= 0 or q <= 0:
        return 0.0
    return max(0.0, v * q / (q + v) * (1 - slippage) * (1 - COMISION) - RED)


def reglas(estrategia):
    return FUENTES[ESTRATEGIAS[estrategia]]


def abrir_posicion(d, usd, estrategia, ahora):
    return {"estrategia": estrategia, "simbolo": d["simbolo"], "mint": d["mint"],
            "tokens": comprar_tokens(usd, d["precio"], d["liq"], reglas(estrategia)["slippage"]), "coste": usd + RED,
            "entrada": d["precio"], "maximo": d["precio"], "ultimo": d["precio"], "liq": d["liq"],
            "liq_entrada": d["liq"], "hora": ahora, "sin_datos": 0, "vender": None, "creador": d.get("creador")}


def falta_precio(p, ahora):
    """Una lectura más sin precio. True si ya hay que darla por perdida."""
    p["sin_datos"] += 1
    ahora_falta = ahora - p.setdefault("sin_desde", ahora)
    p["dudosa"] = ahora_falta >= 60  # al minuto deja de contar en el saldo
    return ahora_falta >= reglas(p["estrategia"])["sin_datos"]


def hay_precio(p, d):
    p.update(ultimo=d["precio"], liq=d["liq"], sin_datos=0, dudosa=False, maximo=max(p["maximo"], d["precio"]))
    p.pop("sin_desde", None)


def valor(p):
    """Lo que darían por una posición ahora mismo, costes incluidos. Sin precio reciente no vale nada."""
    if p.get("dudosa"):
        return 0.0
    return valor_venta(p["tokens"], p["ultimo"], p["liq"], reglas(p["estrategia"])["slippage"])


def motivo_salida(p, ahora, f=None):
    f = f or reglas(p["estrategia"])
    if p["liq"] < p["liq_entrada"] * 0.5:
        return "desplome"  # venden tanto de golpe que se llevan media liquidez
    cambio, pozo, cayo = p["ultimo"] / p["entrada"] - 1, f.get("pozo"), p["ultimo"] <= p["entrada"] * (1 - f["stop"])
    if cayo and not pozo:
        return "stop"
    if pozo and (cayo or p.get("pozo")):
        desde = p.setdefault("pozo", ahora)
        return ("stop de emergencia" if cambio <= -pozo["emergencia"] else "rebote" if cambio >= pozo["rebote"]
                else "sin rebote" if ahora - desde >= pozo["minutos"] * 60 or ahora - p["hora"] >= f["max_min"] * 60 else None)
    plan = p.get("plan")
    if plan and ahora < plan["caduca"]:  # manda la IA
        # Donde se aguanta el pozo, un suelo por debajo de cero vendería justo antes del rebote: no cuenta
        return ("objetivo IA" if cambio >= plan["objetivo"] else "suelo IA" if cambio <= plan["suelo"] and not (pozo and plan["suelo"] < 0)
                else "tiempo" if ahora - p["hora"] >= f["max_min"] * 60 * AGUANTE_IA else None)
    if p["maximo"] >= p["entrada"] * (1 + f["trailing_desde"]) and p["ultimo"] <= p["maximo"] * (1 - f["trailing"]):
        return "stop móvil"
    if f["objetivo"] and p["ultimo"] >= p["entrada"] * (1 + f["objetivo"]):
        return "objetivo"  # las recien creadas se hunden de golpe: se venden subiendo
    if p["maximo"] >= p["entrada"] * (1 + f["asegurar_desde"]) and p["ultimo"] <= p["entrada"] * (1 + f["asegurar"]):
        return "asegurada"  # iba ganando: sale antes de acabar en rojo
    if ahora - p["hora"] >= f["max_min"] * 60:
        return "tiempo"
    return None


def ordenes(p, ahora):
    """A qué subida y a qué bajada se vende ahora mismo, en tanto por uno: (sube, baja, si está aguantando una caída).
    None si mandan las reglas y no hay nada especial que contar."""
    pozo, plan = reglas(p["estrategia"]).get("pozo"), p.get("plan")
    if pozo and p.get("pozo"):
        return pozo["rebote"], -pozo["emergencia"], True
    if plan and ahora < plan["caduca"]:
        return plan["objetivo"], -pozo["emergencia"] if pozo and plan["suelo"] < 0 else plan["suelo"], False
    return None


def resumir(d):
    """Lo justo de cada caso para enseñárselo a la IA la próxima vez."""
    x = d.get("rasgos") or {}
    return {k: v for k, v in x.items() if k != "evolucion"}


def saldo(c):
    """Lo que quedaría si vendieras todo ahora mismo, costes incluidos."""
    return c["efectivo"] + sum(map(valor, c["posiciones"].values()))


def resultados(c):
    """Lo que lleva ganado o perdido cada estrategia, con lo que tiene abierto. Suman saldo - CAPITAL."""
    r = dict.fromkeys(ESTRATEGIAS, 0.0)
    r.update(c["cerrado"])
    for p in c["posiciones"].values():
        r[p["estrategia"]] += valor(p) - p["coste"]
    return r


class Seguimiento:
    """Qué pasa al comprar cada moneda recién creada, también las rechazadas: una compra imaginaria
    de 10 $ con las mismas reglas de venta, mirada cada 30 s. No toca la cartera."""

    def __init__(self, avisar=log):
        self.fichas, self.avisar = {}, avisar

    def apuntar(self, x, motivo, ahora, d=None):
        if len(self.fichas) >= SEGUIDAS_MAX or (d and d["migrada"]):
            return
        # A las vetadas al nacer se las "compra" a los 90 s, como a las demás: así son comparables
        self.fichas[x["curva"], x["etapa"]] = dict(
            simbolo=x["simbolo"], mint=x["mint"], motivo=motivo, desde=ahora if d else x["nacida"] + VENTANA,
            vista=ahora, p=abrir_posicion(d, 10.0, "nuevas", ahora) if d else None)

    def curvas(self, ahora):
        return list(dict.fromkeys(curva for (curva, _), f in self.fichas.items() if f["desde"] <= ahora))

    def revisar(self, datos, consultadas, ahora):
        """Devuelve [(etapa, ficha, resultado en tanto por uno)] de las que ya han terminado."""
        hechas = []
        for clave, f in list(self.fichas.items()):
            d, p = datos.get(clave[0]), f["p"]
            if f["desde"] > ahora or (not d and clave[0] not in consultadas):
                continue
            if p is None and d and "rara" not in d and not d["migrada"] and ahora - f["desde"] <= 90:
                f["p"], f["vista"] = abrir_posicion(dict(d, mint=f["mint"], simbolo=f["simbolo"]), 10.0, "nuevas", ahora), ahora
                continue
            if p is None or (d and ahora - f["vista"] > 120):  # nunca tuvo precio, o un hueco sin mirar
                del self.fichas[clave]
                continue
            if not d or "rara" in d:  # comprada y ya no hay a quién vendérsela: cuenta como pérdida total, no se borra
                if ahora - f["vista"] < 120:
                    continue
                del self.fichas[clave]
                p["vender"] = "desaparecida: pérdida total"
                hechas.append((clave[1], f, -1.0))
                continue
            f["vista"] = ahora
            if d["migrada"]:
                p["vender"], recibido = "migró de mercado", valor(p) * (1 - CASTIGO_MIGRACION)
            else:
                p.update(ultimo=d["precio"], liq=d["liq"], maximo=max(p["maximo"], d["precio"]))
                p["vender"], recibido = motivo_salida(p, ahora), valor(p)
                if not p["vender"]:
                    continue
            del self.fichas[clave]
            r = recibido / p["coste"] - 1
            hechas.append((clave[1], f, r))
            self.avisar("ANALISTA", "%-12s %s a los %s: comprándola, %+.0f%% (%s; máximo %+.0f%%) (%s)" % (
                f["simbolo"], "SÍ" if f["motivo"] == "SÍ" else "NO por «%s»" % f["motivo"],
                "90 s" if clave[1] == "90s" else "5 min", r * 100, p["vender"],
                100 * (p["maximo"] / p["entrada"] - 1), f["mint"]), "rechazadas", solo_archivo=True)
        return hechas


# Fuente de precios y reglas de venta que se aplican a cada grupo de control
BASE_CONTROL = {"control tendencia": "tendencia", "control 90s": "nuevas", "control 5min": "paciente"}


class Laboratorio:
    """Guarda cada señal de cada estrategia, se compre o no y aunque esté vetada, y el recorrido de su precio.
    Con eso el informe repite la operación con otras latencias, costes, salidas y filtros. No toca las carteras."""
    HORIZONTE = {"tend": 125 * 60, "curva": 20 * 60}  # segundos: algo más que el tiempo máximo de cada una
    REPETIR = 3600      # la misma moneda y estrategia, una vez por hora
    MAX_ABIERTAS = 150

    def __init__(self, ruta):
        self.db = sqlite3.connect(ruta)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS senales(id INTEGER PRIMARY KEY, hora REAL, estrategia TEXT, fuente TEXT, simbolo TEXT,
                mint TEXT, pool TEXT, veto TEXT, control INTEGER, rasgos TEXT, modelo INTEGER, cerrada INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS precios(senal INTEGER, hora REAL, precio REAL, liq REAL);
            CREATE INDEX IF NOT EXISTS por_senal ON precios(senal, hora);
            CREATE TABLE IF NOT EXISTS lista_negra(direccion TEXT PRIMARY KEY, motivo TEXT, hora REAL);
        """)
        _peligrosos.update(self.db.execute("SELECT direccion, motivo FROM lista_negra"))
        self.abiertas = {}  # id: {"hora", "fuente", "pool", "ultimo", "apuntado"}
        for i, hora, fuente, pool in self.db.execute("SELECT id, hora, fuente, pool FROM senales WHERE cerrada=0"):
            self.abiertas[i] = dict(hora=hora, fuente=fuente, pool=pool, ultimo=None, apuntado=0.0)

    def guardar_lista_negra(self, ahora):
        self.db.executemany("INSERT OR IGNORE INTO lista_negra VALUES(?,?,?)", [(k, v, ahora) for k, v in _peligrosos.items()])
        self.db.commit()

    def interesa(self, estrategia, pool, ahora):
        return len(self.abiertas) < self.MAX_ABIERTAS and not self.db.execute(
            "SELECT 1 FROM senales WHERE pool=? AND estrategia=? AND hora>?", (pool, estrategia, ahora - self.REPETIR)).fetchone()

    def senal(self, estrategia, d, veto, ahora, control=False):
        fuente = ESTRATEGIAS[BASE_CONTROL.get(estrategia, estrategia)]
        if not d.get("precio") or d.get("migrada") or not self.interesa(estrategia, d["pool"], ahora):
            return None
        i = self.db.execute(
            "INSERT INTO senales(hora, estrategia, fuente, simbolo, mint, pool, veto, control, rasgos, modelo) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (ahora, estrategia, fuente, d["simbolo"], d["mint"], d["pool"], veto, int(control),
             json.dumps(dict(d.get("rasgos") or {}, traza=d.get("traza"), sol=d.get("sol")), ensure_ascii=False), MODELO)).lastrowid
        self.abiertas[i] = dict(hora=ahora, fuente=fuente, pool=d["pool"], ultimo=None, apuntado=0.0)
        self._punto(i, ahora, d["precio"], d["liq"])
        self.db.commit()
        return i

    def _punto(self, i, ahora, precio, liq):
        x = self.abiertas[i]
        if x["ultimo"] != precio or ahora - x["apuntado"] >= 30:  # si no cambia, basta un punto cada 30 s
            self.db.execute("INSERT INTO precios VALUES(?,?,?,?)", (i, ahora, precio, liq))
            x.update(ultimo=precio, apuntado=ahora)

    def pools(self, fuente):
        return list(dict.fromkeys(x["pool"] for x in self.abiertas.values() if x["fuente"] == fuente))

    def apuntar(self, fuente, datos, consultados, ahora):
        for i, x in list(self.abiertas.items()):
            if x["fuente"] != fuente:
                continue
            d = datos.get(x["pool"])
            if d and "rara" not in d:
                migro = d.get("migrada")
                precio = x["ultimo"] or d["precio"]
                self._punto(i, ahora, precio * (1 - CASTIGO_MIGRACION) if migro else d["precio"], d["liq"] or 1.0)
                if migro:  # cambia de mercado: se da por vendida con el castigo de siempre
                    self._cerrar(i)
                    continue
            elif x["pool"] in consultados and x["ultimo"] and ahora - x["apuntado"] >= 300:
                self.db.execute("INSERT INTO precios VALUES(?,?,?,?)", (i, ahora, 1e-18, 1e-6))  # ya no hay mercado: vale cero
                self._cerrar(i)
                continue
            if ahora - x["hora"] > self.HORIZONTE[fuente]:
                self._cerrar(i)
        self.db.commit()

    def _cerrar(self, i):
        self.db.execute("UPDATE senales SET cerrada=1 WHERE id=?", (i,))
        del self.abiertas[i]


# Hasta las 16:50 del 28-12-2026 compraba solo si su probabilidad superaba el empate. Dijo que no a 22 de 23, y esas 22
# habrían quedado en -0,6% de media: ni acertaba ni dejaba aprender. Ahora compra salvo que señale un peligro de la lista.
PELIGROS = {"se_apaga": "se apaga", "venden_mas": "venden más que compran", "pocas_manos": "pocas manos",
            "compras_raras": "compras raras"}
PROMPT_IA = """Revisas las compras de un simulador de memecoins de Solana, con dinero ficticio. La moneda que recibes ya ha \
pasado los filtros del programa, y lo normal es comprarla: la prueba consiste en ver si tú la vendes mejor que las \
reglas, y sin compras no hay prueba. Tu trabajo aquí es apartar solo las que enseñan un peligro concreto en sus datos.

- "peligro": el primero que se cumpla de esta lista, o "ninguno".
  - "se_apaga": el dinero está saliendo ahora. En "evolucion", el SOL lleva varias lecturas seguidas bajando y no se \
recupera; o "ritmo_5min_vs_hora_pct" está por debajo de 50 (100 = el volumen de los últimos 5 minutos va igual que la hora).
  - "venden_mas": en los últimos 5 minutos hay más ventas que compras.
  - "pocas_manos": en "reparto", las "carteras_casi_iguales" suman más del 20 %. Suelen ser de una sola persona, que \
puede venderlas de golpe. O viene "aviso" y además el dinero no está creciendo.
  - "compras_raras": muchas operaciones y casi ninguna venta: puede ser actividad artificial.
  - "ninguno": todo lo demás.
No son un peligro, y no los uses como si lo fueran: tener poco historial o pocos titulares, que falte algún dato, haber \
subido ya, que tu probabilidad sea baja o que otras monedas acabaran mal.

- "objetivo_pct": uno de los de "cuentas", el que veas alcanzable. Después llevarás tú la venta.
- "probabilidad": de 0 a 100, la de llegar a ese objetivo antes que al stop. No decide la compra: sirve para medir si \
aciertas. Sé realista y usa toda la escala. "casos_anteriores" son resultados reales de otras consultas, con las reglas de \
venta por defecto: úsalos solo para esto.
- "motivo": una frase corta en español con los datos que más han pesado. Si hay peligro, con su cifra."""

PROMPT_VENTA = """Llevas la venta de una memecoin de Solana ya comprada, en un simulador. Decide si se vende \
ya o se mantiene, y con qué órdenes.

- "accion": "vender" la vende en la próxima lectura; "mantener" sigue, con estas órdenes:
- "objetivo_pct": al llegar a esta subida desde la compra, se vende sola.
- "suelo_pct": si el precio baja hasta aquí, se vende sola. Solo puede subir, nunca bajar, y debe quedar \
por debajo de "cambio_pct".
- "motivo": una frase corta en español con los datos que más han pesado.

Todos los porcentajes son sobre el precio de compra. Las órdenes se cumplen solas entre una consulta y la \
siguiente, pero el precio solo se lee cada "segundos_entre_lecturas" y estas monedas pueden caer un 50 % de una \
lectura a otra. De eso no protege ningún suelo: solo haber vendido mientras subía. Pon un objetivo alcanzable.

Si en "limites" viene "aguante", en esta estrategia no se vende en la primera caída: un suelo negativo no cuenta. Al \
caer hasta "desde_pct" se espera a que rebote hasta "vende_si_rebota_a_pct", y solo se corta en "stop_pct" o al pasar los \
minutos. Suelen rebotar, pero no todas. Durante la espera usa "vender" si ves que esta no lo hará: el volumen se apaga, \
sale liquidez o las ventas superan con claridad a las compras. La caída por sí sola no es motivo.

"neto_si_vendes_ahora_pct" es lo que se ganaría vendiendo ya, con todos los costes. Recién comprada empieza en \
negativo por ellos: eso no es motivo para vender. Sí lo es que se apague el volumen, que las ventas superen a las \
compras o que salga liquidez.

Busca la mejor ganancia media, no acertar una. "cuentas" dice qué deja cada objetivo, con costes, y cuántas veces \
hay que llegar para compensar los stops: uno muy bajo solo cubre los costes y sale a perder. El dueño prefiere \
asegurar ganancias a esperar una gran subida, y eso se hace subiendo el suelo cuando ya va ganando y vendiendo \
mientras sube. Si muchas "carteras_casi_iguales" pueden vender de golpe, no esperes tanto. \
"objetivo_al_comprar_pct" es la subida que justificó la compra: si vendes siempre mucho antes, las cuentas no \
salen, así que hazlo solo si los datos han empeorado o si ya va cayendo desde su máximo. "casos_anteriores" dice hasta dónde llegaron otras monedas y en qué acabaron con las reglas por defecto y \
contigo: úsalo para calibrar el objetivo, sin sacar reglas de dos o tres casos."""

ESQUEMA_IA = {
    "type": "object", "additionalProperties": False, "required": ["peligro", "objetivo_pct", "probabilidad", "motivo"],
    "properties": {"objetivo_pct": {"type": "integer"},
                   "peligro": {"type": "string", "enum": ["ninguno", *PELIGROS]},
                   "probabilidad": {"type": "integer"}, "motivo": {"type": "string"}}}
ESQUEMA_VENTA = {
    "type": "object", "additionalProperties": False, "required": ["accion", "objetivo_pct", "suelo_pct", "motivo"],
    "properties": {"accion": {"type": "string", "enum": ["mantener", "vender"]},
                   "objetivo_pct": {"type": "integer"}, "suelo_pct": {"type": "integer"}, "motivo": {"type": "string"}}}


def leer_clave():
    """OPENAI_API_KEY de ia/.env, o None. También mira en con-ia, donde la guardaba la primera versión."""
    aqui = os.path.dirname(os.path.abspath(__file__))
    for carpeta in ("ia", "con-ia"):
        try:
            with open(os.path.join(aqui, carpeta, ".env"), encoding="utf-8-sig") as f:
                for linea in f:
                    k, _, v = linea.partition("=")
                    v = v.strip().strip("\"'")
                    if k.strip() == "OPENAI_API_KEY" and re.fullmatch(r"[\x21-\x7e]{20,}", v):
                        return v
        except (OSError, UnicodeDecodeError):
            pass
    return None


def cuentas(estrategia, liq, objetivo=None):
    """Lo que deja una compra de SOMBRA dólares al llegar al objetivo y al saltar el stop, en % y con costes."""
    f = reglas(estrategia)
    tokens = comprar_tokens(SOMBRA, 1.0, liq, f["slippage"])
    # El stop se ejecuta en la lectura siguiente: de media, unos 3 puntos más abajo
    gana, pierde = (100 * (valor_venta(tokens, p, liq, f["slippage"]) / (SOMBRA + RED) - 1)
                    for p in (1 + (objetivo or f["objetivo"]), 1 - f["stop"] - 0.03))
    return {"si_llega_al_objetivo_pct": round(gana, 1), "si_salta_el_stop_pct": round(pierde, 1),
            "acierto_para_empatar_pct": round(100 * -pierde / (gana - pierde))}


def tabla_de_cuentas(estrategia, liq, objetivos):
    return [{"objetivo_pct": round(100 * o), "deja_neto_pct": k["si_llega_al_objetivo_pct"],
             "acierto_para_empatar_pct": k["acierto_para_empatar_pct"]} for o in objetivos for k in [cuentas(estrategia, liq, o)]]


def pedir_a_ia(clave, instrucciones, esquema, caso):
    """Devuelve (respuesta como diccionario, coste en USD, estado). La respuesta va vacía si no está completa."""
    r = pedir("https://%s/v1/responses" % OPENAI, {
        "model": MODELO_IA, "instructions": instrucciones, "input": json.dumps(caso, ensure_ascii=False),
        "max_output_tokens": 4000, "store": False, "reasoning": {"effort": ESFUERZO_IA},
        "text": {"format": {"type": "json_schema", "name": "decision", "strict": True, "schema": esquema}},
    }, clave, espera=CADUCA_IA)
    uso, (entrada, salida) = r.get("usage") or {}, PRECIOS_IA[MODELO_IA]
    # x1.25: escribir en la caché cuesta un 25% más; se cuenta siempre para no quedarse corto
    coste = (num(uso.get("input_tokens"), 0) * entrada * 1.25 + num(uso.get("output_tokens"), 0) * salida) / 1e6
    texto = "".join(c.get("text", "") for o in r.get("output") or [] if o.get("type") == "message"
                    for c in o.get("content") or [] if c.get("type") == "output_text")
    try:
        x = json.loads(texto) if r.get("status") == "completed" else {}
    except ValueError:
        x = {}
    return x if isinstance(x, dict) else {}, coste, limpiar(r.get("status"), 20)


def consultar_ia(clave, caso):
    """¿Se compra? (decisión, probabilidad, motivo, coste en USD, objetivo en tanto por uno).
    Si la respuesta no sirve, decisión None."""
    x, coste, estado = pedir_a_ia(clave, PROMPT_IA, ESQUEMA_IA, caso)
    try:
        if x["peligro"] == "ninguno" or x["peligro"] in PELIGROS:
            peligro = PELIGROS.get(x["peligro"])
            return ("no" if peligro else "media", min(100, max(0, int(x["probabilidad"]))),
                    limpiar((peligro + ". " if peligro else "") + str(x["motivo"]), 200), coste,
                    min(OBJETIVOS_IA, key=lambda o: abs(100 * o - int(x["objetivo_pct"]))))
    except (ValueError, KeyError, TypeError):
        pass
    return None, 0, "respuesta no válida (%s)" % estado, coste, None


def consultar_venta(clave, caso):
    """¿Se vende? (acción, objetivo y suelo en tanto por uno, motivo, coste en USD). Si no sirve, acción None."""
    x, coste, estado = pedir_a_ia(clave, PROMPT_VENTA, ESQUEMA_VENTA, caso)
    try:
        if x["accion"] in ("mantener", "vender"):
            return x["accion"], int(x["objetivo_pct"]) / 100, int(x["suelo_pct"]) / 100, limpiar(x["motivo"], 200), coste
    except (ValueError, KeyError, TypeError):
        pass
    return None, 0.0, 0.0, "respuesta no válida (%s)" % estado, coste


class Juez:
    """Pregunta a la IA en hilos aparte: mientras piensa, el bot sigue vigilando las ventas."""

    def __init__(self, clave, consultar=consultar_ia, consultar_venta=consultar_venta):
        self.clave, self.consultar, self.consultar_venta = clave, consultar, consultar_venta
        self.en_vuelo, self.hechas, self.ventas = set(), queue.Queue(), queue.Queue()

    def preguntar(self, estrategia, d, caso, ahora):
        self.en_vuelo.add(d["pool"])
        threading.Thread(target=self._pensar, daemon=True, args=(
            self.consultar, caso, (None, 0), self.hechas, (estrategia, d), ahora)).start()

    def preguntar_venta(self, pool, comprada, cambio, caso, ahora):
        self.en_vuelo.add(("venta", pool))
        threading.Thread(target=self._pensar, daemon=True, args=(
            self.consultar_venta, caso, (None, 0.0, 0.0), self.ventas, (pool, comprada, cambio), ahora)).start()

    def _pensar(self, consultar, caso, nada, cola, quien, ahora):
        try:
            v = consultar(self.clave, caso)
        except Exception as e:  # sin red, sin saldo, clave mala: no se compra, y se vende con las reglas
            v = (*nada, "fallo de la IA (%s)" % limpiar(e, 80), 0.0)
        cola.put((*quien, v, ahora))

    def recoger(self):
        r = []
        while not self.hechas.empty():
            x = self.hechas.get()
            self.en_vuelo.discard(x[1]["pool"])
            r.append(x)
        return r

    def recoger_ventas(self):
        r = []
        while not self.ventas.empty():
            x = self.ventas.get()
            self.en_vuelo.discard(("venta", x[0]))
            r.append(x)
        return r


# Lo que hace falta para recalcular cada venta por separado
COLUMNAS_NUEVAS = ("modelo", "precio_senal", "precio_entrada", "precio_salida", "liq_entrada", "liq_salida", "maximo", "retraso")


def por_que_no_compra(c, ahora, freno=False):
    """Motivo por el que la cartera no puede comprar nada ahora, o None."""
    return ("apagada por pérdidas" if c["muerta"] else "la cuenta no cuadra" if c.get("descuadre")
            else "freno manual" if freno else c["parada"] if c["parada"]
            else "pérdida de la semana" if c.get("parada_semana")
            else "pausa por racha" if ahora < c.get("pausa_hasta", 0) else None)


class Motor:
    """La cartera: compra, vende y guarda."""

    def __init__(self, ruta, riesgo=riesgo, avisar=log, juez=None, quien="sin"):
        self.db = sqlite3.connect(ruta)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS estado(clave TEXT PRIMARY KEY, valor TEXT);
            CREATE TABLE IF NOT EXISTS operaciones(estrategia TEXT, simbolo TEXT, mint TEXT,
                entrada REAL, salida REAL, coste REAL, recibido REAL, motivo TEXT, traza TEXT);
            CREATE TABLE IF NOT EXISTS dias(dia TEXT, inicio REAL, fin REAL);
            CREATE TABLE IF NOT EXISTS saldos(hora REAL, valores TEXT);
            CREATE TABLE IF NOT EXISTS seguidas(hora REAL, etapa TEXT, simbolo TEXT, mint TEXT, motivo TEXT,
                resultado REAL, maximo REAL, salida TEXT);
            CREATE TABLE IF NOT EXISTS memoria(tipo TEXT, clave TEXT, veces INTEGER, ultima REAL,
                PRIMARY KEY(tipo, clave));
            CREATE TABLE IF NOT EXISTS ia(hora REAL, estrategia TEXT, simbolo TEXT, mint TEXT, decision TEXT,
                probabilidad INTEGER, motivo TEXT, resultado REAL, maximo REAL, salida TEXT, rasgos TEXT,
                entrada REAL);
        """)
        if "entrada" not in [x[1] for x in self.db.execute("PRAGMA table_info(ia)")]:  # de una versión anterior
            self.db.execute("ALTER TABLE ia ADD COLUMN entrada REAL")
        hay = [x[1] for x in self.db.execute("PRAGMA table_info(operaciones)")]
        for columna in COLUMNAS_NUEVAS:
            if columna not in hay:
                self.db.execute("ALTER TABLE operaciones ADD COLUMN %s REAL" % columna)
        self.riesgo, self.avisar, self.juez, self.quien = riesgo, avisar, juez, quien
        self.vetadas, self.freno = set(), False
        self.recargar()

    def recargar(self):
        """Vuelve al último estado guardado (al arrancar, o si una tarea falla a medias)."""
        self.db.rollback()
        fila = self.db.execute("SELECT valor FROM estado WHERE clave='motor'").fetchone()
        self.e = json.loads(fila[0]) if fila else None

    def guardar(self):
        self.db.execute("INSERT OR REPLACE INTO estado VALUES('motor',?)", (json.dumps(self.e),))
        self.db.commit()

    def en_uso(self, fuente):
        if not self.e:
            return []
        c = self.e["cartera"]
        return list(dict.fromkeys(k.split("|")[0] for grupo in (c["posiciones"], c["pendientes"], self.e["sombra"])
                                  for k, p in grupo.items() if ESTRATEGIAS[p["estrategia"]] == fuente))

    # --- IA
    def gasto_ia(self, ahora, suma=0.0):
        hoy, g = dt.datetime.fromtimestamp(ahora).strftime("%Y-%m-%d"), self.e["gasto_ia"]
        if g["dia"] != hoy:
            g.update(dia=hoy, usd=0.0, avisado=False, avisado_ventas=False)
        g["usd"] += suma
        g["total"] += suma
        return g["usd"]

    def cobrar_ia(self, c, estrategia, coste, ahora):
        self.gasto_ia(ahora, coste)
        c["efectivo"] -= coste
        c["costes"] += coste
        c["cerrado"][estrategia] = c["cerrado"].get(estrategia, 0.0) - coste

    def preguntar_ia(self, estrategia, d, ahora, aviso=None):
        if d["pool"] in self.juez.en_vuelo:
            return
        if self.gasto_ia(ahora) >= GASTO_COMPRAS:
            if not self.e["gasto_ia"]["avisado"]:
                self.e["gasto_ia"]["avisado"] = True
                self.avisar("IA", "llega al tope de compras de hoy (%.2f $): no compro más hasta mañana, "
                            "sigo con las ventas" % GASTO_COMPRAS, "cartera")
            return
        casos = [dict(json.loads(x[0]), decision=x[1], resultado_neto_pct=round(100 * x[2], 1)) for x in self.db.execute(
            "SELECT rasgos, decision, resultado FROM ia WHERE estrategia=? ORDER BY hora DESC LIMIT ?", (estrategia, EJEMPLOS_IA))]
        self.juez.preguntar(estrategia, dict(d), {
            "estrategia": estrategia, "cuentas": tabla_de_cuentas(estrategia, d["liq"], OBJETIVOS_IA),
            "si_salta_el_stop_pct": cuentas(estrategia, d["liq"])["si_salta_el_stop_pct"], **({"aviso": aviso} if aviso else {}),
            "minutos_maximos": reglas(estrategia)["max_min"] * AGUANTE_IA,
            "datos": d.get("rasgos"), "casos_anteriores": casos}, ahora)

    def recoger_ia(self, ahora):
        """Apunta lo que ha respondido la IA y devuelve [(estrategia, moneda)] de las que sí se compran."""
        c, si = self.e["cartera"], []
        for estrategia, d, (decision, prob, motivo, coste, *resto), desde in self.juez.recoger() if self.juez else []:
            self.cobrar_ia(c, estrategia, coste, ahora)
            # En tendencia la señal se repite: se espera antes de volver a preguntar. En la curva llega una vez por
            # estrategia, y un «no» a los 90 s no debe impedir que la mire Paciente a los 5 minutos
            espera = ESPERA_IA * 60 if ESTRATEGIAS[estrategia] == "tend" else 0
            if decision is None:
                c["bloqueadas"][d["pool"]] = ahora + min(300, espera)
                self.avisar("IA", "NO  %-12s %s" % (d["simbolo"], motivo), estrategia)
                continue
            objetivo = resto[0]
            empate = cuentas(estrategia, d["liq"], objetivo)["acierto_para_empatar_pct"]
            self.avisar("IA", "%s %-12s %d%% de llegar a %+.0f%% (empata con %d%%): %s" % (
                "NO " if decision == "no" else "SÍ " if decision == "media" else "SÍ, muy claro ", d["simbolo"], prob,
                100 * objetivo, empate, motivo), estrategia)
            tarde = ahora - desde > CADUCA_IA + 10
            repetida = any(k.split("|")[0] == d["pool"] for k in self.e["sombra"])
            if not tarde and not (repetida and decision == "no"):  # un «no» repetido no es un caso nuevo
                self.e["sombra"]["%s|%.0f" % (d["pool"], ahora)] = dict(
                    estrategia=estrategia, simbolo=d["simbolo"], mint=d["mint"], decision=decision, prob=prob,
                    motivo=motivo, rasgos=resumir(d), desde=ahora, p=None)
            if decision == "no" or tarde:
                c["bloqueadas"][d["pool"]] = ahora + espera
            else:
                si.append((estrategia, dict(d, usd=IMPORTES[decision], objetivo_ia=objetivo,
                                            traza="IA %s, %d%% de llegar a %+.0f%%; %s" % (
                                                decision, prob, 100 * objetivo, d.get("traza", "")))))
        return si

    def revisar_ventas(self, c, fuente, datos, ahora):
        """Pregunta a la IA qué hacer con cada posición: cada cierto tiempo, o antes si el precio se ha movido."""
        cada, minimo, salto = REVISAR_IA[fuente]
        for pool, p in c["posiciones"].items() if self.juez else ():
            if p["vender"] or p["sin_datos"] or pool not in datos or ESTRATEGIAS[p["estrategia"]] != fuente:
                continue
            cambio, camino = p["ultimo"] / p["entrada"] - 1, p.setdefault("camino", [])
            if not camino or ahora - camino[-1][0] >= cada / 4:
                camino.append([ahora, round(cambio, 3)])
                if len(camino) > 40:  # lo antiguo, con menos detalle
                    p["camino"] = camino = camino[:-10][::2] + camino[-10:]
            u = p.get("revisada")
            # Si el precio no se ha movido desde la última vez, no hay nada nuevo que preguntar: sus órdenes siguen puestas
            movido = abs(cambio - u[1]) if u else 0
            if ("venta", pool) in self.juez.en_vuelo or u and ahora - u[0] < (
                    minimo if movido >= salto else cada if movido >= 0.02 else CADUCA_PLAN * cada * 0.75):
                continue
            if self.gasto_ia(ahora) >= GASTO_IA_DIA:
                if not self.e["gasto_ia"].get("avisado_ventas"):
                    self.e["gasto_ia"]["avisado_ventas"] = True
                    self.avisar("IA", "llega al tope de %.2f $ de hoy: hasta mañana vendo con las reglas" % GASTO_IA_DIA, "cartera")
                return
            p["revisada"] = [ahora, cambio]
            self.juez.preguntar_venta(pool, p["hora"], cambio, self.caso_venta(p, datos[pool], cambio, ahora), ahora)

    def caso_venta(self, p, d, cambio, ahora):
        pct, f, plan = lambda x: round(100 * x, 1), reglas(p["estrategia"]), p.get("plan")
        pozo = f.get("pozo")
        casos = [{"maximo_pct": pct(m), "final_con_reglas_pct": pct(r), "salida_con_reglas": s,
                  "final_contigo_pct": None if t is None else pct(t)} for m, r, s, t in self.db.execute(
            "SELECT maximo, resultado, salida, (SELECT recibido / coste - 1 FROM operaciones o WHERE o.mint = i.mint "
            "AND ABS(o.entrada - i.entrada) < 60) FROM ia i WHERE estrategia=? ORDER BY hora DESC LIMIT ?",
            (p["estrategia"], EJEMPLOS_IA))]
        return {
            "estrategia": p["estrategia"], "minutos_desde_la_compra": round((ahora - p["hora"]) / 60, 1),
            "cambio_pct": pct(cambio), "maximo_pct": pct(p["maximo"] / p["entrada"] - 1),
            "neto_si_vendes_ahora_pct": pct(valor(p) / p["coste"] - 1),
            "ordenes_actuales": {"objetivo_pct": pct(plan["objetivo"]), "suelo_pct": pct(plan["suelo"])} if plan else None,
            "limites": dict({"stop_pct": -pct(pozo["emergencia"] if pozo else f["stop"]), "minutos_maximos": f["max_min"] * AGUANTE_IA,
                             "segundos_entre_lecturas": CICLO_NUEVA}, **({"aguante": {
                                 "desde_pct": -pct(f["stop"]), "vende_si_rebota_a_pct": pct(pozo["rebote"]), "minutos": pozo["minutos"],
                                 "minutos_esperando": round((ahora - p["pozo"]) / 60, 1) if p.get("pozo") else None}} if pozo else {})),
            "objetivo_al_comprar_pct": pct(p["objetivo_ia"]) if p.get("objetivo_ia") else None,
            "cuentas": tabla_de_cuentas(p["estrategia"], p["liq_entrada"], (0.1, 0.2, 0.3, 0.45, 0.6, 1.0)),
            "reglas_por_defecto": f, "recorrido_minuto_y_pct": [[round((t - p["hora"]) / 60, 1), pct(x)] for t, x in p["camino"]],
            "liquidez_desde_la_compra_pct": pct(p["liq"] / p["liq_entrada"] - 1),
            "datos_ahora": dict(d.get("rasgos") or {"sol_dentro": round(d.get("sol", 0), 1)},
                                **{"reparto": x[1]["reparto"] for x in [_antecedentes.get(p["mint"])] if x and x[1]}),
            "casos_anteriores": casos}

    def recoger_ventas(self, c, ahora):
        """Aplica lo que ha decidido la IA sobre las posiciones abiertas. Se vende en la lectura siguiente."""
        for pool, comprada, cambio, (accion, objetivo, suelo, motivo, coste), desde in self.juez.recoger_ventas() if self.juez else []:
            p = c["posiciones"].get(pool)
            estrategia = p["estrategia"] if p else "tendencia"
            self.cobrar_ia(c, estrategia, coste, ahora)
            if not p or p["hora"] != comprada or p["vender"] or ahora - desde > CADUCA_IA + 10:
                continue
            f, plan = reglas(estrategia), p.get("plan")
            if accion is None:
                self.avisar("IA", "no me aclaro con %s: %s. Mientras, valen %s" % (
                    p["simbolo"], motivo, "mis últimas órdenes" if plan and ahora < plan["caduca"] else "las reglas"), estrategia)
            elif accion == "vender":
                p["vender"], p["porque"] = "IA: vender", motivo
                self.avisar("IA", "VENDER %-9s (%+.0f%%): %s" % (p["simbolo"], 100 * cambio, motivo), estrategia)
            else:
                # El suelo no pasa del precio que vio, no baja del stop y nunca retrocede
                suelo = max(min(suelo, cambio - 0.03), -f["stop"], plan["suelo"] if plan else -1.0)
                p["plan"] = {"objetivo": min(5.0, max(objetivo, 0.05, cambio + 0.01)), "suelo": suelo,
                             "caduca": ahora + CADUCA_PLAN * REVISAR_IA[ESTRATEGIAS[estrategia]][0]}
                p["porque"] = motivo
                sube, baja, _ = ordenes(p, ahora)
                self.avisar("IA", "MANTENER %-9s (%+.0f%%), vende a %+.0f%% o si baja a %+.0f%%: %s" % (
                    p["simbolo"], 100 * cambio, 100 * sube, 100 * baja, motivo), estrategia)

    def seguir_sombras(self, fuente, datos, consultados, ahora):
        """Compra imaginaria de cada moneda consultada, con las mismas reglas que las de verdad."""
        for clave, f in list(self.e["sombra"].items()):
            if ESTRATEGIAS[f["estrategia"]] != fuente:
                continue
            pool = clave.split("|")[0]
            d, p, recibido = datos.get(pool), f["p"], None
            d = None if d and "rara" in d else d
            if p is None:
                if d and not d.get("migrada"):
                    f["p"] = abrir_posicion(dict(d, simbolo=f["simbolo"], mint=f["mint"]), SOMBRA, f["estrategia"], ahora)
                elif d or ahora - f["desde"] > 120:
                    del self.e["sombra"][clave]
                continue
            if d and d.get("migrada"):
                p["vender"], recibido = "migró de mercado", valor(p) * (1 - CASTIGO_MIGRACION)
            elif d:
                hay_precio(p, d)
                if p["vender"]:
                    recibido = valor(p)
                else:
                    p["vender"] = motivo_salida(p, ahora)
            elif pool in consultados:
                if falta_precio(p, ahora):
                    p["vender"], recibido = "desaparecida: pérdida total", 0.0
            if recibido is None:
                continue
            del self.e["sombra"][clave]
            r = recibido / p["coste"] - 1
            self.db.execute("INSERT INTO ia VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
                ahora, f["estrategia"], f["simbolo"], f["mint"], f["decision"], f["prob"], f["motivo"], r,
                p["maximo"] / p["entrada"] - 1, p["vender"], json.dumps(f["rasgos"], ensure_ascii=False), p["hora"]))
            self.avisar("IA", "resultado de %s, dijo «%s» (%d%%): comprándola, %+.0f%% (%s)" % (
                f["simbolo"], f["decision"], f["prob"], r * 100, p["vender"]), f["estrategia"], solo_archivo=True)

    def cerrar(self, c, pool, recibido, ahora):
        p = c["posiciones"].pop(pool)
        c["efectivo"] += recibido
        c["costes"] += max(0.0, p["tokens"] * p["ultimo"] - recibido) if recibido else 0.0
        c["bloqueadas"][pool] = ahora + ESPERA_REENTRADA * 60
        c["cerrado"][p["estrategia"]] = c["cerrado"].get(p["estrategia"], 0.0) + recibido - p["coste"]
        cambio, tope = (100 * (p[k] / p["entrada"] - 1) for k in ("ultimo", "maximo"))
        s = ahora - p["hora"]
        c["racha"] = 0 if recibido > p["coste"] else c.get("racha", 0) + 1
        if RACHA and c["racha"] >= RACHA:
            c.update(racha=0, pausa_hasta=ahora + PAUSA_RACHA * 60)
            self.avisar("RIESGO", "PARA: %d pérdidas seguidas. %d minutos sin comprar" % (RACHA, PAUSA_RACHA), "cartera")
        self.db.execute("INSERT INTO operaciones(estrategia, simbolo, mint, entrada, salida, coste, recibido, motivo, traza, %s) "
                        "VALUES(%s)" % (", ".join(COLUMNAS_NUEVAS), ",".join("?" * (9 + len(COLUMNAS_NUEVAS)))),
                        (p["estrategia"], p["simbolo"], p["mint"], p["hora"], ahora, p["coste"], recibido, p["vender"],
                         "%s; precio %+.0f%%, máximo %+.0f%%%s" % (p["traza"], cambio, tope, "; IA: " + p["porque"] if p.get("porque") else ""),
                         p.get("modelo", 1), p.get("esperado"), p["entrada"], p["ultimo"], p["liq_entrada"], p["liq"], p["maximo"],
                         p.get("retraso")))
        self.avisar("EJECUTOR", "VENDE  %-12s %+7.2f $  (%s a los %s; precio %+.0f%%, máximo %+.0f%%; saldo %.2f $) (%s)" % (
            p["simbolo"], recibido - p["coste"], p["vender"], "%.0f s" % s if s < 120 else "%.0f min" % (s / 60),
            cambio, tope, saldo(c), p["mint"]), p["estrategia"])

    def ejecutar_ventas(self, c, fuente, datos, consultados, ahora):
        for pool, p in list(c["posiciones"].items()):
            if ESTRATEGIAS[p["estrategia"]] != fuente:
                continue
            d = datos.get(pool)
            d = None if d and "rara" in d else d
            if d and d.get("migrada"):
                p["vender"] = "migró de mercado"
                self.cerrar(c, pool, valor(p) * (1 - CASTIGO_MIGRACION), ahora)
            elif d:
                hay_precio(p, d)
                if p["vender"]:  # decidida en la lectura anterior: se ejecuta al precio de ahora
                    self.cerrar(c, pool, valor(p), ahora)
            elif pool in consultados:
                if falta_precio(p, ahora):
                    p["vender"] = "desaparecida: pérdida total"
                    self.cerrar(c, pool, 0.0, ahora)

    def ejecutar_compras(self, c, fuente, datos, ahora):
        for pool, q in list(c["pendientes"].items()):
            if ESTRATEGIAS[q["estrategia"]] != fuente:
                continue
            del c["pendientes"][pool]
            d = datos.get(pool)
            d = None if d and "rara" in d else d
            usd = min(q["usd"], self.tamano(c, d["liq"] if d else 0))
            cambio = d["precio"] / q["precio"] - 1 if d else 0
            motivo = ("sin precio" if not d else "ya migró" if d.get("migrada")
                      else "poca liquidez" if d["liq"] < FUENTES[fuente]["liq_min"]
                      else "ya había subido un %.0f%%" % (cambio * 100) if cambio > MAX_SUBIDA_ESPERA
                      else "la señal es de hace %.0f s" % (ahora - q["hora"]) if ahora - q.get("hora", ahora) > DATO_CADUCADO
                      else "no cabe en los límites de riesgo" if usd < 1 else None)
            if motivo:
                self.avisar("EJECUTOR", "CANCELA %-11s %s" % (q["simbolo"], motivo), q["estrategia"])
                if self.juez:  # que no vuelva a preguntar enseguida por la misma
                    c["bloqueadas"][pool] = ahora + 300
                continue
            p = abrir_posicion(dict(d, simbolo=q["simbolo"], mint=q["mint"]), usd, q["estrategia"], ahora)
            p.update(traza=q["traza"], modelo=MODELO, esperado=q["precio"], retraso=ahora - q.get("hora", ahora),
                     creador=q.get("creador"), objetivo_ia=q.get("objetivo_ia"))
            c["efectivo"] -= p["coste"]
            c["costes"] += p["coste"] - p["tokens"] * d["precio"]
            c["posiciones"][pool] = p
            self.avisar("EJECUTOR", "COMPRA %-12s %7.2f $  (%+.1f%% respecto a la señal; %s) (%s)" % (
                q["simbolo"], usd, cambio * 100, q["traza"], q["mint"]), q["estrategia"])

    def decidir_salidas(self, c, fuente, ahora):
        for p in c["posiciones"].values():
            if p["vender"] or p["sin_datos"] or ESTRATEGIAS[p["estrategia"]] != fuente:
                continue
            esperaba = p.get("pozo")
            p["vender"] = motivo_salida(p, ahora)
            if p.get("pozo") and not esperaba and not p["vender"]:
                pozo = reglas(p["estrategia"])["pozo"]
                self.avisar("SALIDAS", "aguanto %-11s (precio %+.0f%%): vendo si rebota a %+.0f%%, si baja a %+.0f%% o a los %d min" % (
                    p["simbolo"], 100 * (p["ultimo"] / p["entrada"] - 1), 100 * pozo["rebote"], -100 * pozo["emergencia"], pozo["minutos"]), p["estrategia"])
            if p["vender"]:
                self.avisar("SALIDAS", "vender %-12s %s (%s)" % (
                    p["simbolo"], p["vender"],
                    "quedan %.0f $ en el mercado; el precio en pantalla ya no vale" % p["liq"]
                    if p["vender"] == "desplome" else
                    "precio %+.0f%%" % (100 * (p["ultimo"] / p["entrada"] - 1))), p["estrategia"])

    def tamano(self, c, liq):
        """Lo más que se puede poner en una compra, en USD, con todos los límites a la vez."""
        s = saldo(c)
        metido = sum(p["coste"] for p in c["posiciones"].values())
        return min(s * RIESGO_OPERACION - RED, liq / 2 * PARTE_DEL_POOL, s * EXPOSICION - metido - RED, c["efectivo"] - RED)

    def topes(self, c, ahora):
        s = saldo(c)
        c["maximo"] = max(c["maximo"], s)
        c["caida"] = max(c["caida"], 1 - s / c["maximo"])
        # Un tope quitado en ajustes.json levanta también la parada que ya hubiera puesto
        if not c["muerta"] and (c["parada"] == "tope de pérdida" and not TOPE_PERDIDA or c.get("parada_semana") and not TOPE_SEMANA
                                or ahora < c.get("pausa_hasta", 0) and not RACHA):
            c.update(parada=None if c["parada"] == "tope de pérdida" and not TOPE_PERDIDA else c["parada"],
                     parada_semana=bool(c.get("parada_semana") and TOPE_SEMANA), pausa_hasta=c.get("pausa_hasta", 0) if RACHA else 0)
            self.avisar("RIESGO", "sin tope de pérdidas (ajustes.json): vuelvo a comprar", "cartera")
        semana = dt.datetime.fromtimestamp(ahora).strftime("%G-%V")
        if c.get("semana") != semana:
            c.update(semana=semana, inicio_semana=s, parada_semana=False)
        if not c["muerta"] and s <= CAPITAL * (1 - APAGADO):
            c["muerta"] = True
            self.avisar("RIESGO", "PARA: apagado definitivo, saldo %.2f $" % s, "cartera")
        if TOPE_SEMANA and not c["parada_semana"] and s <= c["inicio_semana"] * (1 - TOPE_SEMANA):
            c["parada_semana"] = True
            self.avisar("RIESGO", "PARA: pérdida de la semana, saldo %.2f $. No compra hasta el lunes" % s, "cartera")
        motivo = ("tope de ganancia" if TOPE_GANANCIA and s >= c["inicio_dia"] * (1 + TOPE_GANANCIA)
                  else "tope de pérdida" if TOPE_PERDIDA and s <= c["inicio_dia"] * (1 - TOPE_PERDIDA) else None)
        if motivo and not c["parada"]:
            c["parada"] = motivo
            self.avisar("RIESGO", "PARA: %s, saldo %.2f $. No compra hasta mañana" % (motivo, s), "cartera")
        if motivo == "tope de ganancia" or c["muerta"] or self.freno:  # al perder no se malvende: ya están los stops
            for p in c["posiciones"].values():
                p["vender"] = p["vender"] or ("freno manual" if self.freno else motivo or "apagado definitivo")
        # Lo que entra y lo que sale tiene que cuadrar siempre
        debe = CAPITAL + sum(c["cerrado"].values()) - sum(p["coste"] for p in c["posiciones"].values())
        if abs(debe - c["efectivo"]) > 0.01 and not c.get("descuadre"):
            c["descuadre"] = True
            self.avisar("RIESGO", "PARA: la cuenta no cuadra (%.4f $). No compra más hasta revisarlo" % (c["efectivo"] - debe), "cartera")

    def elegir(self, c, candidatas, ahora):
        c["bloqueadas"] = {k: v for k, v in c["bloqueadas"].items() if v > ahora}
        parada = por_que_no_compra(c, ahora, self.freno)
        if parada:
            c["pendientes"].clear()
        for estrategia, d in candidatas:
            pool, ocupa = d["pool"], [*c["posiciones"].values(), *c["pendientes"].values()]
            curva = ESTRATEGIAS[estrategia] == "curva"  # en tendencia la señal se repite cada 10 s: no se escribe cada vez
            if pool in c["posiciones"] or pool in c["pendientes"] or pool in c["bloqueadas"]:
                if curva:
                    self.avisar("JEFE", "no compro %s: ya comprada antes" % d["simbolo"], estrategia)
                continue
            motivo, aviso = self.riesgo(d), None
            if motivo and self.juez and lo_decide_la_ia(d, motivo):
                motivo, aviso = None, motivo
            if motivo:
                if pool not in self.vetadas:  # una vez por moneda, no en cada lectura
                    self.vetadas.add(pool)
                    self.avisar("RIESGO", "NO  %-12s %s" % (d["simbolo"], motivo), estrategia)
                continue
            if self.juez and "usd" not in d:  # la IA opina de todo lo que pasa los filtros, se pueda comprar o no
                self.preguntar_ia(estrategia, d, ahora, aviso)
                continue
            pega = ("estrategia apagada" if estrategia in APAGADAS else parada
                    or ("cartera llena" if len(ocupa) >= MAX_POSICIONES
                        else "estrategia llena" if sum(p["estrategia"] == estrategia for p in ocupa) >= MAX_POR_ESTRATEGIA
                        else "ya hay una del mismo creador" if d.get("creador")
                        and sum(p.get("creador") == d["creador"] for p in ocupa) >= MAX_POR_CREADOR
                        else "ya hay una con ese nombre" if any(p["simbolo"].lower() == d["simbolo"].lower() for p in ocupa)
                        else None))
            if pega:
                if curva or self.juez:
                    self.avisar("JEFE", "no compro %s: %s" % (d["simbolo"], pega), estrategia)
                if self.juez and not curva:  # ya ha opinado: que no vuelva a preguntar enseguida
                    c["bloqueadas"][pool] = ahora + ESPERA_IA * 60
                continue
            # Se ejecuta en la próxima lectura: nadie compra al precio exacto de la señal
            c["pendientes"][pool] = {k: d.get(k) for k in ("precio", "simbolo", "mint", "creador", "objetivo_ia")}
            c["pendientes"][pool].update(estrategia=estrategia, traza=d.get("traza", ""), usd=d.get("usd", SIN_IA), hora=ahora)
            self.avisar("JEFE", "encarga al EJECUTOR comprar %s" % d["simbolo"], estrategia)

    def tick(self, fuente, ahora, datos, consultados, candidatas):
        hoy = dt.datetime.fromtimestamp(ahora).strftime("%Y-%m-%d")
        if self.e is None:
            self.e = {"reglas": REGLAS, "inicio": ahora, "vistas": 0, "motivos": {"90s": {}, "5min": {}},
                      "seguidas": {"90s": {}, "5min": {}}, "activo": dict.fromkeys(FUENTES, 0.0), "ultima": {},
                      "sombra": {}, "gasto_ia": {"dia": hoy, "usd": 0.0, "total": 0.0, "avisado": False},
                      "cartera": {"efectivo": CAPITAL, "posiciones": {}, "pendientes": {}, "cerrado": {},
                                  "bloqueadas": dict(self.db.execute("SELECT clave, ultima FROM memoria WHERE tipo='bloqueada'")),
                                  "dia": hoy, "inicio_dia": CAPITAL, "parada": None, "muerta": False,
                                  "maximo": CAPITAL, "caida": 0.0, "costes": 0.0}}
        c = self.e["cartera"]
        if consultados:
            self.e["activo"][fuente] += min(30.0, max(0.0, ahora - self.e["ultima"].get(fuente, ahora)))
        self.e["ultima"][fuente] = ahora
        self.ejecutar_ventas(c, fuente, datos, consultados, ahora)
        self.seguir_sombras(fuente, datos, consultados, ahora)
        if c["dia"] != hoy:
            s = saldo(c)
            self.db.execute("INSERT INTO dias VALUES(?,?,?)", (c["dia"], c["inicio_dia"], s))
            self.avisar("DIARIO", "cierra el %s: %.2f -> %.2f $ (%+.1f%%)" % (
                c["dia"], c["inicio_dia"], s, 100 * (s / c["inicio_dia"] - 1)), "cartera")
            c.update(dia=hoy, inicio_dia=s, parada=c["parada"] if c["muerta"] else None)
        self.ejecutar_compras(c, fuente, datos, ahora)
        self.recoger_ventas(c, ahora)
        self.decidir_salidas(c, fuente, ahora)
        self.revisar_ventas(c, fuente, datos, ahora)
        self.topes(c, ahora)
        self.elegir(c, self.recoger_ia(ahora) + candidatas, ahora)
        self.guardar()

    def apuntar_seguidas(self, hechas, ahora):
        for etapa, f, r in hechas:
            x = self.e["seguidas"][etapa].setdefault(f["motivo"], [0, 0.0, 0])  # cuántas, suma, con ganancia
            x[0], x[1], x[2] = x[0] + 1, x[1] + r, x[2] + (r > 0)
            self.db.execute("INSERT INTO seguidas VALUES(?,?,?,?,?,?,?,?)", (
                ahora, etapa, f["simbolo"], f["mint"], f["motivo"], r, f["p"]["maximo"] / f["p"]["entrada"] - 1, f["p"]["vender"]))
        self.guardar()

    def apuntar_saldo(self, ahora, sol=None):
        c = self.e["cartera"]
        r = {k: round(v, 4) for k, v in (("cartera", saldo(c)), *resultados(c).items())}
        if sol:
            r["sol"] = round(sol, 4)
        self.db.execute("INSERT INTO saldos VALUES(?,?)", (ahora, json.dumps(r)))
        self.db.execute("DELETE FROM seguidas WHERE hora < ?", (ahora - 14 * 86400,))
        self.db.commit()
        return r


# ---------------------------------------------------------------- comandos
RUTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_papel.db")
RUTA_IA = os.path.join(os.path.dirname(RUTA), "ia", "bot_papel.db")  # la cartera con IA
RUTA_LAB = os.path.join(os.path.dirname(RUTA), "laboratorio.db")
AJUSTES = os.path.join(os.path.dirname(RUTA), "ajustes.json")  # límites de riesgo cambiados a mano
FRENO = os.path.splitext(RUTA)[0] + ".freno"  # mientras exista: vende todo y no compra
PARAR = os.path.splitext(RUTA)[0] + ".parar"  # si aparece este archivo, el bot para: lo crea la app en Windows
WINDOWS = os.name == "nt"
PYTHON = "py" if WINDOWS else "python3"


def cargar_ajustes(ruta=None):
    """Aplica ajustes.json. Lo que no se entienda o se salga de lo permitido se ignora y se avisa. Devuelve los avisos."""
    try:
        with open(ruta or AJUSTES, encoding="utf-8-sig") as f:
            pedido = json.load(f)
        if not isinstance(pedido, dict):
            raise ValueError("no es un objeto JSON")
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        return ["ajustes.json no se puede leer (%s): uso los límites de siempre" % limpiar(e, 80)]
    avisos = []
    for k, v in pedido.items():
        if k not in AJUSTABLES or isinstance(v, bool) or not isinstance(v, (int, float)):
            avisos.append("ajustes.json: ignoro %s" % limpiar(k, 40))
            continue
        bajo, alto = AJUSTABLES[k]
        if not bajo <= v <= alto:
            avisos.append("ajustes.json: %s tiene que estar entre %s y %s; dejo %s" % (k, bajo, alto, globals()[k]))
            continue
        globals()[k] = type(globals()[k])(v)
        avisos.append("ajustes.json: %s = %s" % (k, globals()[k]))
    return avisos


def ayuda_ssl(e):
    if "CERTIFICATE_VERIFY_FAILED" not in str(e):
        return
    if WINDOWS:  # Windows descarga cada certificado raíz la primera vez que Edge lo necesita
        log("JEFE", "a Windows le falta un certificado: abre en Edge https://%s y https://%s y repite. "
            "Si sigue igual, algo de tu red o tu antivirus inspecciona la conexión" % (DEXS, PORTAL))
    else:
        log("JEFE", "tu Python no encuentra los certificados: usa /usr/bin/python3 en su lugar")


def comprobar():
    fallos = []

    def probar(nombre, f):
        try:
            print("%-26s OK    %s" % (nombre, f()))
        except (*ERRORES, struct.error) as e:
            fallos.append(nombre)
            print("%-26s FALLO %s" % (nombre, e))
            ayuda_ssl(e)

    guardado = {}

    def sol():
        guardado["testigo"], guardado["sol"] = par_de_sol()
        return "SOL a %.2f $" % guardado["sol"]

    def tendencia():
        pools = descubrir(*LISTAS[0])
        if not pools:
            raise ValueError("lista vacía")
        datos, _ = precios(list(dict.fromkeys(pools))[:29], guardado["testigo"], time.time())
        datos.pop(guardado["testigo"], None)
        guardado["datos"] = datos
        if not datos:
            raise ValueError("hay monedas pero no llegan sus precios")
        return "%d monedas con precio, %d con señal ahora" % (len(datos), sum(map(senal, datos.values())))

    def cadena():
        leidos = leer_mercados(list(guardado["datos"]), guardado["sol"])
        dif = sorted(abs(x["precio"] / guardado["datos"][p]["precio"] - 1) for p, x in leidos.items())
        if not dif:
            raise ValueError("ninguna de las %d monedas se ha podido leer" % len(guardado["datos"]))
        if dif[len(dif) // 2] > 0.1:
            raise ValueError("no cuadra con DexScreener: difieren un %.0f%%" % (100 * dif[len(dif) // 2]))
        return "%d mercados leídos; difieren de DexScreener un %.1f%% (la mediana)" % (len(dif), 100 * dif[len(dif) // 2])

    def reparto():
        d = next(iter(guardado["datos"].values()))
        x = reparto_en_cadena(d["mint"], d["pool"])
        return "sin dato: se usará solo RugCheck" if x is None else "las 10 mayores tienen el %.0f%%" % x["diez_mayores_pct"]

    def nuevas():
        ws, limite = conectar_portal(), time.time() + 60
        try:
            while time.time() < limite:
                x = leer_lanzamiento(json.loads(ws.recibir()))
                if x:
                    guardado["nueva"] = x
                    return "acaba de nacer %s" % x["simbolo"]
        finally:
            ws.s.close()
        raise ValueError("un minuto sin ninguna moneda nueva")

    def curva():
        x = guardado["nueva"]
        for _ in range(5):  # la blockchain tarda unos segundos en confirmarla
            time.sleep(2)
            datos, _ = leer_curvas([x["curva"]], guardado["sol"])
            if datos:
                d = datos[x["curva"]]
                return "%s: %s" % (x["simbolo"], d.get("rara") or "precio %.9f $" % d["precio"])
        raise ValueError("no encuentro %s en la blockchain (repite la prueba)" % x["simbolo"])

    def contrato():
        x = guardado["nueva"]
        info = rpc("getAccountInfo", x["mint"], {"encoding": "jsonParsed"})["value"]["data"]["parsed"]["info"]
        return "acuñar: %s, congelar: %s" % tuple(
            "nadie" if info[k] is None else "ALGUIEN PUEDE" for k in ("mintAuthority", "freezeAuthority"))

    def rugcheck():
        x = antecedentes(USDC)
        if not x:
            raise ValueError("no contesta")
        return "contesta; %s titulares" % x["reparto"]["titulares"]

    def ia():
        clave = leer_clave()
        if not clave:
            return "sin clave de OpenAI: solo correrá la cartera sin IA"
        v = consultar_ia(clave, {"estrategia": "prueba", "nombre": "PRUEBA", "datos": {"liquidez_usd": 0}})
        if not v[0]:
            raise ValueError(v[2])
        return "%s responde «%s» (%.5f $)" % (MODELO_IA, v[0], v[3])

    probar("Precio de SOL", sol)
    probar("Monedas en tendencia", tendencia)
    probar("Reservas en la blockchain", cadena)
    probar("Reparto de una moneda", reparto)
    probar("Monedas nuevas (en vivo)", nuevas)
    probar("Precio en la blockchain", curva)
    probar("Revisión del contrato", contrato)
    probar("Antecedentes (RugCheck)", rugcheck)
    probar("IA", ia)
    print("\nTodo listo: %s bot_papel.py correr" % PYTHON if not fallos else "\nFalla algo: no arranques el bot todavía.")
    return 1 if fallos else 0


class Jefe:
    """Lleva la agenda: qué tarea toca, cuándo, y qué pasa si falla."""

    def __init__(self, motores, testigo, sol_usd, laboratorio=None):
        self.motores, self.testigo, self.sol_usd, self.lab = motores, testigo, sol_usd, laboratorio
        self.dex, self.fiables, self.ultimo_control, self.azar, self.apuntados = {}, {}, 0.0, random.Random(), 0
        self.seguimiento, self.cola = Seguimiento(), queue.Queue()
        self.portero = Portero(seguir=self.seguimiento.apuntar, al_azar=self.control_nueva)
        self.portero.recordar(motores[0].db, time.time())
        if motores[0].e:
            self.portero.vistas, self.portero.motivos = motores[0].e["vistas"], motores[0].e["motivos"]
        self.tendencias, self.turno, self.fallos_scout = {}, 0, 0
        self.estado = {}  # pool en tendencia: (hasta cuándo no se vuelve a mirar, filtro que no pasa o None)
        # [segundos entre veces, quién, qué, función, próxima vez, fallos seguidos, veces, segundos gastados]
        self.agenda = [
            [DESCUBRIR_CADA, "SCOUT", "buscar monedas en tendencia", self.buscar_tendencias, 0.0, 0, 0, 0.0],
            [CICLO_NUEVA, "ANALISTA", "revisar monedas nuevas y sus posiciones", self.ciclo_nueva, 0.0, 0, 0, 0.0],
            [CICLO_TEND, "ANALISTA", "revisar tendencias y sus posiciones", self.ciclo_tend, 0.0, 0, 0, 0.0],
            [CICLO_SEGUIR, "ANALISTA", "seguir a las rechazadas", self.seguir, time.time() + CICLO_SEGUIR, 0, 0, 0.0],
            [300, "DIARIO", "apuntar el saldo", self.resumen, 0.0, 0, 0, 0.0],
            [60, "JEFE", "comprobar que todo va al día", self.pulso, time.time() + 60, 0, 0, 0.0],
        ]

    def en_uso(self, fuente):
        return list(dict.fromkeys([k for m in self.motores for k in m.en_uso(fuente)] + (self.lab.pools(fuente) if self.lab else [])))

    def control_nueva(self, grupo, d, ahora):
        """Una de cada veinte monedas decididas, al azar y sin mirar el resultado: el listón que tiene que batir el filtro."""
        if self.lab and self.azar.random() < 0.05:
            self.lab.senal(grupo, d, None, ahora, control=True)

    def vetar(self, d):
        """Motivo de veto para el laboratorio. Un fallo aquí no debe parar la tarea."""
        try:
            return riesgo(d)
        except ERRORES as e:
            return "sin dato: %s" % limpiar(e, 40)

    def en_cadena(self, datos, pools):
        """Cambia el precio de DexScreener, que puede llegar tarde, por el de las reservas del mercado en la blockchain.
        La primera vez exige que los dos se parezcan: si no, esa moneda sigue con DexScreener."""
        try:
            leidos = leer_mercados([p for p in pools if self.fiables.get(p) is not False], self.sol_usd)
        except ERRORES as e:
            log("ANALISTA", "fallo leyendo mercados en la blockchain (%s): sigo con DexScreener" % limpiar(e, 80), solo_archivo=True)
            return {}
        bien = {}
        for pool, x in leidos.items():
            dex = datos.get(pool)
            if pool not in self.fiables and dex:
                parecido = 0.6 < x["precio"] / dex["precio"] < 1.67
                self.fiables[pool] = parecido
                log("ANALISTA", "%s: precio en cadena %+.1f%% respecto a DexScreener%s" % (
                    dex["simbolo"], 100 * (x["precio"] / dex["precio"] - 1), "" if parecido else ": no cuadra, no lo uso"),
                    solo_archivo=True)
            if self.fiables.get(pool):
                bien[pool] = x
        return bien

    def buscar_tendencias(self, t):
        tiempo, pagina = LISTAS[self.turno % len(LISTAS)]
        self.turno += 1
        try:
            pools = descubrir(tiempo, pagina)
            self.fallos_scout = 0
        except ERRORES as e:
            self.fallos_scout += 1
            espera = min(DESCUBRIR_CADA * 2 ** self.fallos_scout, 900)
            log("SCOUT", "fallo buscando tendencias (%s); reintento en %d s" % (e, espera), "tendencia")
            return t + espera
        frescas = sum(p not in self.tendencias for p in pools)
        self.tendencias.update(dict.fromkeys(pools, t))
        recientes = sorted(((v, k) for k, v in self.tendencias.items() if t - v < 7200), reverse=True)[:TENDENCIAS_MAX]
        self.tendencias = {k: v for v, k in recientes}
        self.estado = {k: v for k, v in self.estado.items() if k in self.tendencias}
        log("SCOUT", "lista de %s, página %d: %d monedas, %d no vistas" % (tiempo, pagina, len(pools), frescas), "tendencia", solo_archivo=True)
        if self.turno % len(LISTAS) == 0:  # el resumen, una vez por ronda
            cuenta = collections.Counter(motivo for _, motivo in self.estado.values())
            pasan = cuenta.pop(None, 0)
            log("SCOUT", "vigilo %d monedas en tendencia: %d pasan los filtros%s" % (
                len(self.tendencias), pasan,
                "; fuera: " + ", ".join("%d %s" % (n, k) for k, n in cuenta.most_common()) if cuenta else ""), "tendencia")

    def ciclo_tend(self, t):
        pools = list(dict.fromkeys([*self.en_uso("tend"), *(p for p in self.tendencias if self.estado.get(p, (0,))[0] <= t)]))
        datos, consultados = precios(pools, self.testigo, t)
        self.sol_usd = datos.pop(self.testigo, {}).get("precio", self.sol_usd)
        for p in consultados & self.tendencias.keys():
            motivo = por_que_no_apta(datos.get(p))
            self.estado[p] = (t + REPOSO[motivo] if motivo else 0, motivo)
        aptas = [d for d in datos.values() if apta(d)]
        for pool, x in self.en_cadena(datos, list(dict.fromkeys(
                [d["pool"] for d in aptas if senal(d)] + [p for p in self.en_uso("tend") if p in datos]))).items():
            datos[pool].update(x)
        self.dex.update(datos)
        con_senal = sorted(filter(senal, aptas), key=lambda d: -d["vol_h1"] / d["liq"])
        for d in con_senal:
            d["traza"] = "%+.0f%% en 5 min, volumen 1 h %.0f $, liquidez %.0f $, %.1f h de mercado, %.1f compras por venta" % (
                d["m5"], d["vol_h1"], d["liq"], d["edad"] / 60, d["compras_h1"] / max(1, d["ventas_h1"]))
        log("ANALISTA", "tendencias: %d con precio, %d pasan filtros, %d con señal%s" % (
            len(datos), len(aptas), len(con_senal),
            ": " + ", ".join(d["simbolo"] for d in con_senal[:5]) if con_senal else ""), "tendencia", solo_archivo=True)
        if self.lab:
            for d in con_senal:
                if self.lab.interesa("tendencia", d["pool"], t):
                    self.lab.senal("tendencia", d, self.vetar(d), t)
            if t - self.ultimo_control > 600:  # cada 10 minutos, una al azar con los mismos filtros pero sin señal
                self.ultimo_control = t
                otras = [d for d in aptas if not senal(d) and self.lab.interesa("control tendencia", d["pool"], t)]
                for d in self.azar.sample(otras, min(3, len(otras))):
                    if not self.vetar(d):
                        self.lab.senal("control tendencia", d, None, t, control=True)
                        break
            self.lab.apuntar("tend", datos, consultados, t)
            if len(_peligrosos) != self.apuntados:
                self.lab.guardar_lista_negra(t)
                self.apuntados = len(_peligrosos)
        for m in self.motores:
            m.tick("tend", t, datos, consultados, [("tendencia", d) for d in con_senal])

    def ciclo_nueva(self, t):
        while not self.cola.empty():
            self.portero.nace(self.cola.get(), t)
        curvas = list(dict.fromkeys([*self.en_uso("curva"), *self.portero.vigiladas]))
        datos, consultadas = leer_curvas(curvas, self.sol_usd) if curvas else ({}, set())
        si = self.portero.revisar(datos, consultadas, t)
        if self.lab:
            for estrategia, d in si:
                self.lab.senal(estrategia, d, self.vetar(d), t)
            self.lab.apuntar("curva", datos, consultadas, t)
        for m in self.motores:
            m.tick("curva", t, datos, consultadas, si)
            m.e.update(vistas=self.portero.vistas, motivos=self.portero.motivos)
        # Las de tendencia que importan, también cada 2 s: entre dos lecturas de DexScreener caben desplomes enteros
        pools = [p for p in self.en_uso("tend") if self.fiables.get(p) and p in self.dex]
        if pools:
            rapidos = {p: dict(self.dex[p], **x) for p, x in self.en_cadena({}, pools).items()}
            if rapidos:
                if self.lab:
                    self.lab.apuntar("tend", rapidos, set(), t)
                for m in self.motores:
                    m.tick("tend", t, rapidos, set(rapidos), [])

    def seguir(self, t):
        curvas = self.seguimiento.curvas(t)
        if curvas:
            hechas = self.seguimiento.revisar(*leer_curvas(curvas, self.sol_usd), t)
            for m in self.motores:
                if m.e:
                    m.apuntar_seguidas(hechas, t)

    def resumen(self, t):
        for m in self.motores:
            if m.e:
                r = m.apuntar_saldo(t, self.sol_usd)
                m.avisar("DIARIO", "saldo %.2f $: %s" % (r["cartera"], ", ".join("%s %+.2f" % (k, r[k]) for k in ESTRATEGIAS)))
        for k in list(self.dex):  # no guardar para siempre lo de monedas que ya nadie mira
            if len(self.dex) > 2000:
                del self.dex[k]

    def pulso(self, t):
        for m in self.motores:
            m.avisar("JEFE", "último minuto: "
                     + "; ".join("%s %d veces (%.1f s)" % (x[2], x[6], x[7]) for x in self.agenda[:4])
                     + "; observando %d nuevas y %d tendencias, siguiendo %d, %d posiciones abiertas" % (
                         len(self.portero.vigiladas), len(self.tendencias), len(self.seguimiento.fichas),
                         len(m.e["cartera"]["posiciones"]) if m.e else 0), solo_archivo=True)
        for x in self.agenda:
            x[6], x[7] = 0, 0.0

    def vuelta(self):
        """Hace lo que toque ahora y devuelve cuántos segundos faltan para lo siguiente."""
        for x in self.agenda:
            t = time.time()
            if t < x[4]:
                continue
            x[4] = t + x[0]
            try:
                x[4] = x[3](t) or x[4]
                x[5] = 0
            except Exception as e:  # un fallo inesperado no debe tumbar un bot de semanas
                x[5] += 1
                log("JEFE", "%s ha fallado al %s (%r), van %d seguidas; vuelvo al último estado guardado" % (
                    x[1], x[2], e, x[5]))
                _registro.debug("detalle", exc_info=True)
                for m in self.motores:
                    m.recargar()
                if self.lab:
                    self.lab.db.rollback()
                if x[5] >= 20:
                    raise SystemExit("Demasiados fallos seguidos. Mira el final de bot_papel.log")
            x[6] += 1
            tarda = time.time() - t
            x[7] += tarda
            if tarda > 8:
                log("JEFE", "fallo de ritmo: %s ha tardado %.0f s, y mientras no se vigilan las ventas" % (x[2], tarda))
        return max(0.05, min(x[4] for x in self.agenda) - time.time())


def archivar_si_cambian_reglas(ruta):
    """No mezcla resultados de reglas distintas: guarda los viejos aparte. Conserva la memoria de creadores
    y las monedas que aún no se pueden volver a comprar."""
    if not os.path.exists(ruta):
        return
    m = Motor(ruta)
    viejas = m.e and m.e.get("reglas", 1) != REGLAS
    bloqueadas = m.e["cartera"].get("bloqueadas", {}) if viejas else {}
    for _ in range(40):  # la app lee la base cada segundo: espera a un momento en que no la esté usando
        if not m.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            break
        time.sleep(0.1)
    m.db.close()
    if not viejas:
        return
    destino = "%s-antiguo-%s.db" % (os.path.splitext(ruta)[0], time.strftime("%Y%m%d-%H%M%S"))
    for intento in range(40):
        try:
            os.rename(ruta, destino)
            break
        except PermissionError:
            if intento == 39:
                raise
            time.sleep(0.1)
    m = Motor(ruta)
    m.db.execute("ATTACH ? AS viejo", (destino,))
    m.db.execute("INSERT INTO memoria SELECT * FROM viejo.memoria WHERE tipo <> 'bloqueada'")
    m.db.executemany("INSERT INTO memoria VALUES('bloqueada',?,0,?)", bloqueadas.items())
    m.db.commit()
    m.db.close()
    log("JEFE", "las reglas han cambiado: guardo los datos viejos en %s y empiezo de cero" % os.path.basename(destino))


def echar_cerrojo():
    """Impide que haya dos bots a la vez en la misma carpeta. Devuelve None si ya hay uno."""
    cerrojo = open(RUTA + ".lock", "w")
    try:
        if WINDOWS:
            import msvcrt
            msvcrt.locking(cerrojo.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(cerrojo, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        cerrojo.close()
        return None
    return cerrojo


def quitar_aviso_de_parar():
    try:
        os.remove(PARAR)
    except OSError:
        pass


def preparar_windows():
    """Mientras el bot corre: el PC no se suspende solo y un clic en la ventana no lo deja congelado."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32")
    k.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    k.SetThreadExecutionState(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED; se anula al cerrar el bot
    k.GetStdHandle.argtypes, k.GetStdHandle.restype = [wintypes.DWORD], wintypes.HANDLE
    k.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    entrada, modo = k.GetStdHandle(0xFFFFFFF6), wintypes.DWORD()  # STD_INPUT_HANDLE
    if k.GetConsoleMode(entrada, ctypes.byref(modo)):
        k.SetConsoleMode(entrada, modo.value & ~0x40 | 0x80)  # sin edición rápida


def probar_clave(clave):
    """Una pregunta de prueba, para saber desde el principio si la IA contesta."""
    try:
        t = time.time()
        v = consultar_ia(clave, {"estrategia": "prueba", "nombre": "PRUEBA", "datos": {"liquidez_usd": 0}})
        if v[0]:
            return "encendida: %s contesta en %.0f s; tope %.2f $ al día" % (MODELO_IA, time.time() - t, GASTO_IA_DIA)
        fallo = v[2]
    except Exception as e:
        codigo = getattr(e, "code", None)
        fallo = {401: "la clave no vale", 403: "la clave no tiene permiso", 404: "la cuenta no tiene acceso a " + MODELO_IA,
                 429: "la cuenta de OpenAI no tiene saldo o ha llegado a su límite"}.get(codigo) or limpiar(e, 80)
    return "ha fallado la prueba: %s. Mientras no conteste, esta cartera no compra" % fallo


def correr():
    os.umask(0o077)
    cerrojo = echar_cerrojo()
    if not cerrojo:
        print("El bot ya está en marcha en otra ventana.")
        return 1
    quitar_aviso_de_parar()
    if WINDOWS:
        preparar_windows()
    clave, archivos = leer_clave(), {"sin": os.path.splitext(RUTA)[0] + ".log"}
    if clave:
        os.makedirs(os.path.dirname(RUTA_IA), exist_ok=True)
        archivos["con"] = os.path.splitext(RUTA_IA)[0] + ".log"
    abrir_registro(archivos)
    try:
        testigo, sol_usd = par_de_sol()
    except ERRORES as e:
        log("JEFE", "no consigo el precio de SOL (%s). Prueba: %s bot_papel.py comprobar" % (e, PYTHON))
        ayuda_ssl(e)
        return 1
    motores = []
    for quien, ruta in (("sin", RUTA), ("con", RUTA_IA)) if clave else (("sin", RUTA),):
        archivar_si_cambian_reglas(ruta)
        motores.append(Motor(ruta, avisar=functools.partial(log, quien=quien), quien=quien,
                             juez=Juez(clave) if quien == "con" else None))
    for aviso in cargar_ajustes():
        log("RIESGO", aviso, "cartera")
    jefe = Jefe(motores, testigo, sol_usd, Laboratorio(RUTA_LAB))
    log("JEFE", "arranco EN SIMULADO, sin dinero real. SOL a %.2f $. Ctrl+C para parar" % sol_usd, "cartera")
    for m in motores:
        m.avisar("JEFE", "retomo la cartera guardada" if m.e else "cartera nueva de %.0f $ ficticios" % CAPITAL)
    if clave:
        motores[1].avisar("IA", probar_clave(clave), "cartera")
    else:
        log("JEFE", "sin clave de OpenAI: solo corre la cartera sin IA")
    log("JEFE", "agenda: SCOUT escucha monedas nuevas en vivo; "
        + "; ".join("%s, %s cada %d s" % (x[1], x[2], x[0]) for x in jefe.agenda))
    threading.Thread(target=escuchar, args=(jefe.cola,), daemon=True).start()
    try:
        while True:
            time.sleep(jefe.vuelta())
            freno = os.path.exists(FRENO)
            for m in motores:
                if m.freno != freno:
                    m.freno = freno
                    m.avisar("RIESGO", "FRENO puesto: vendo todo y no compro" if freno else "freno quitado: vuelvo a comprar", "cartera")
            if os.path.exists(PARAR):
                quitar_aviso_de_parar()
                raise KeyboardInterrupt
    except KeyboardInterrupt:
        for m in motores:
            m.db.rollback()
        jefe.lab.db.commit()
        log("JEFE", "parado. Lo guardado se retoma al volver a arrancar", "cartera")
    return 0


def veredicto(c, dias, ops, sin_mejor):
    if c["muerta"]:
        return "APAGADA: perdió el %d%%" % (100 * (1 - saldo(c) / CAPITAL))
    if dias < DIAS_MINIMOS or ops < OPS_MINIMAS:
        return "MUESTRA INSUFICIENTE (%d/%d días, %d/%d operaciones)" % (dias, DIAS_MINIMOS, ops, OPS_MINIMAS)
    if saldo(c) <= CAPITAL:
        return "NO GANA"
    if sin_mejor <= 0:
        return "SUERTE: sin su mejor operación, pierde"
    return "AGUANTA, pero el pasado no garantiza nada"


def a_ciegas(e):
    """(cuántas, media en tanto por uno) de comprar cualquier moneda recién creada a los 90 s."""
    filas = e["seguidas"]["90s"].values()
    n = sum(x[0] for x in filas)
    return n, sum(x[1] for x in filas) / n if n else 0.0


# Cada compra de la cartera con IA: lo que sacó ella y lo que habrían sacado las reglas
COMPARA_VENTAS = """SELECT o.estrategia, o.recibido / o.coste - 1, i.resultado FROM operaciones o
    JOIN ia i ON i.mint = o.mint AND ABS(i.entrada - o.entrada) < 60"""


def informe_ia(m):
    """¿Acierta la IA? Compara lo que dieron las que quiso comprar con las que descartó."""
    filas = m.db.execute("SELECT decision, resultado, probabilidad FROM ia").fetchall()
    print("\nLA IA (gasto total %.3f $). Resultado de cada moneda consultada, comprada o no:" % m.e["gasto_ia"]["total"])
    if not filas:
        print("  aún no hay ninguna terminada\n")
        return
    for nombre, quiere in (("no", ("no",)), ("media", ("media",)), ("alta", ("alta",)), ("todas", ("no", "media", "alta"))):
        v = [f for f in filas if f[0] in quiere]
        if v:
            print("  %-6s %4d monedas   media %+6.1f%%   con ganancia %3.0f%%   la IA esperaba %3.0f%%" % (
                nombre, len(v), 100 * sum(f[1] for f in v) / len(v), 100 * sum(f[1] > 0 for f in v) / len(v),
                sum(f[2] for f in v) / len(v)))
    v = m.db.execute(COMPARA_VENTAS).fetchall()
    if v:
        print("  Al vender: la IA %+.1f%% de media, las reglas %+.1f%% con las mismas %d monedas" % (
            100 * sum(x[1] for x in v) / len(v), 100 * sum(x[2] for x in v) / len(v), len(v)))
    si, no = [f[1] for f in filas if f[0] != "no"], [f[1] for f in filas if f[0] == "no"]
    if min(len(si), len(no)) < 50:
        print("  Veredicto: faltan datos (%d/50 sí, %d/50 no)\n" % (len(si), len(no)))
    else:
        a, b = sum(si) / len(si), sum(no) / len(no)
        print("  Veredicto: %s\n" % ("NO APORTA: las que descarta van igual o mejor" if a <= b else
                                    "ELIGE MEJOR, pero aun así pierde" if a <= 0 else "ELIGE MEJOR y gana"))


def informe():
    hay = False
    for titulo, ruta in (("SIN IA", RUTA), ("CON IA", RUTA_IA)):
        m = Motor(ruta) if os.path.exists(ruta) else None
        if m and m.e and m.e.get("reglas") == REGLAS:
            print("%s==================== %s ====================" % ("\n\n" if hay else "", titulo))
            informe_de(m, titulo == "CON IA")
            hay = True
    if not hay:
        print("Aún no hay datos. Arranca antes: %s bot_papel.py correr" % PYTHON)
    return 0 if hay else 1


def informe_de(m, con_ia):
    e, c = m.e, m.e["cartera"]
    total, s = max(1.0, max(e["ultima"].values()) - e["inicio"]), saldo(c)
    ops = m.db.execute("SELECT estrategia, recibido-coste, recibido/coste-1 FROM operaciones").fetchall()
    dias = m.db.execute("SELECT COUNT(*) FROM dias").fetchone()[0]
    print("Simulado durante %.1f h. Activo: %s\n" % (total / 3600, ", ".join(
        "%s %.0f%%" % (f, min(100, 100 * a / total)) for f, a in e["activo"].items())))
    print("CARTERA  %.2f $  (%+.1f%%)   abiertas %d   ventas %d   costes %.2f $   peor caída %.1f%%" % (
        s, (s / CAPITAL - 1) * 100, len(c["posiciones"]), len(ops), c["costes"], c["caida"] * 100))
    print("%s\n" % veredicto(c, dias, len(ops), s - CAPITAL - max([o[1] for o in ops], default=0)))
    print("%-11s %11s %9s %7s %8s %16s" % ("estrategia", "resultado", "abiertas", "ventas", "acierto", "media por venta"))
    for n, r in resultados(c).items():
        v = [o[2] for o in ops if o[0] == n]
        print("%-11s %+9.2f $ %9d %7d %8s %16s" % (
            n, r, sum(p["estrategia"] == n for p in c["posiciones"].values()), len(v),
            "%.0f%%" % (100 * sum(x > 0 for x in v) / len(v)) if v else "-",
            "%+.1f%%" % (100 * sum(v) / len(v)) if v else "-"))
    if con_ia:
        informe_ia(m)
    n, media = a_ciegas(e)
    if n:
        print("%-11s %9s   %9s %7d %8s %+15.1f%%   <- cualquier moneda nueva, sin filtro" % (
            "a ciegas", "", "", n, "", media * 100))
    for etapa, titulo in (("90s", "a los 90 segundos"), ("5min", "a los 5 minutos")):
        if not e["motivos"][etapa]:
            continue
        print("\nMonedas nuevas, %s%36s %12s %12s" % (titulo, "cuántas", "habrían dado", "con ganancia"))
        for motivo, veces in sorted(e["motivos"][etapa].items(), key=lambda kv: -kv[1]):
            x = e["seguidas"][etapa].get(motivo)
            print("  %-40s %19d %12s %12s" % (
                motivo if motivo == "SÍ" else "NO: " + motivo, veces,
                "%+.1f%%" % (100 * x[1] / x[0]) if x else "-", "%.0f%%" % (100 * x[2] / x[0]) if x else "-"))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):  # un nombre raro de moneda no debe dar error al escribirlo
        sys.stdout.reconfigure(errors="replace")
    abrir_registro()
    orden = {"comprobar": comprobar, "correr": correr, "informe": informe}.get(sys.argv[1] if len(sys.argv) == 2 else "")
    if not orden:
        print(__doc__)
        sys.exit(2)
    sys.exit(orden())
