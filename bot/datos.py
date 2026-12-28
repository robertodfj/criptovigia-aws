"""
Lo que leen el panel de escritorio (panel.py) y el web (web.py): las carteras y los registros del bot. Solo lectura.
"""
from __future__ import annotations

import collections
import json
import os
import re
import sqlite3
import time

import bot_papel as bot

WINDOWS = os.name == "nt"
TITULOS = {"cartera": "Cartera", "tendencia": "Tendencia", "nuevas": "Nuevas", "paciente": "Paciente", "amplio": "Amplio"}
AYUDA = {
    "cartera": "Todo junto. Pulsa una estrategia para ver solo lo suyo.",
    "tendencia": "Monedas con volumen y subiendo, de 15 minutos a 30 días.",
    "nuevas": "Recién creadas: decide a los 90 segundos, si ha entrado un mínimo de 3 SOL.",
    "paciente": "Recién creadas: decide a los 5 minutos, si ha entrado un mínimo de 3 SOL.",
    "amplio": "Recién creadas: decide a los 90 segundos, si han entrado de 1 a 3 SOL."}


def abrir_para_leer(ruta):
    """Abre un registro sin estorbar: en Windows, abierto de la forma normal, el bot no podría rotarlo."""
    if not WINDOWS:
        return open(ruta, "rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes
    crear = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    crear.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                      wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    crear.restype = wintypes.HANDLE
    # GENERIC_READ; compartir lectura, escritura y borrado; OPEN_EXISTING; FILE_ATTRIBUTE_NORMAL
    h = crear(ruta, 0x80000000, 7, None, 3, 0x80, None)
    if h == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY), "rb")


class Datos:
    LINEA = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \[(\w+) *\] (?:\[(\w+)\] )?(.*)$")

    def __init__(self, carpeta):
        base = os.path.join(carpeta, "bot_papel")
        self.db, self.log, self.cerrojo = base + ".db", base + ".log", base + ".db.lock"
        self.estado, self.operaciones, self.dias, self.antigua = None, [], 0, False
        self.ia = []         # (estrategia, decisión, resultado) de cada moneda consultada y ya terminada
        self.ventas_ia = []  # (estrategia, lo que sacó la IA, lo que habrían sacado las reglas) de cada compra suya
        self.lineas = collections.deque(maxlen=30_000)  # (hora, agente, marca, texto)
        self.nuevas = []                                # líneas llegadas en la última lectura
        self.ultimas = {}
        self.curvas, self.guardadas = {n: [] for n in TITULOS}, 0  # [(instante, valor)], última fila leída
        self.pos, self.inodo, self.resto, self.inicio, self.error = 0, None, b"", None, ""
        try:  # el registro anterior, si ya ha rotado
            with abrir_para_leer(self.log + ".1") as f:
                for linea in f:
                    self._apuntar(linea)
        except OSError:
            pass

    def _apuntar(self, cruda):
        m = self.LINEA.match(cruda.decode("utf-8", "replace").rstrip("\r\n"))
        if not m:
            return
        hora, agente, marca, texto = m.groups()
        x = (time.mktime(time.strptime(hora, "%Y-%m-%d %H:%M:%S")), agente, marca or "", texto)
        self.lineas.append(x)
        self.nuevas.append(x)
        self.ultimas[agente] = x

    def _leer_log(self):
        try:
            datos = os.stat(self.log)
        except OSError:
            return
        if self.inodo is not None and (datos.st_ino != self.inodo or datos.st_size < self.pos):
            if datos.st_ino != self.inodo:  # ha rotado: termina el viejo antes de pasar al nuevo
                try:
                    if os.stat(self.log + ".1").st_ino == self.inodo:
                        self._leer_desde(self.log + ".1")
                except OSError:
                    pass
            self.pos, self.resto = 0, b""
        self.inodo = datos.st_ino
        self._leer_desde(self.log)

    def _leer_desde(self, ruta):
        with abrir_para_leer(ruta) as f:
            f.seek(self.pos)
            trozo = f.read()
        self.pos += len(trozo)
        *lineas, self.resto = (self.resto + trozo).split(b"\n")
        for linea in lineas:
            self._apuntar(linea)

    def _leer_db(self):
        if not os.path.exists(self.db):
            self.estado, self.antigua = None, False
            return
        db = sqlite3.connect(self.db, timeout=1)
        try:
            db.execute("PRAGMA query_only=ON")
            fila = db.execute("SELECT valor FROM estado WHERE clave='motor'").fetchone()
            e = json.loads(fila[0]) if fila else None
            self.estado = e if e and e.get("reglas") == bot.REGLAS else None  # datos de otra versión: como si no hubiera
            self.antigua = bool(e) and not self.estado
            if not self.estado:
                return
            if e["inicio"] != self.inicio:  # cartera nueva: fuera las curvas de la anterior
                self.inicio, self.guardadas = e["inicio"], 0
                self.curvas = {n: [] for n in TITULOS}
            self.operaciones = db.execute("SELECT estrategia, simbolo, entrada, salida, coste, recibido, motivo, mint, traza "
                                          "FROM operaciones ORDER BY salida").fetchall()
            self.dias = db.execute("SELECT COUNT(*) FROM dias").fetchone()[0]
            self.ia = db.execute("SELECT estrategia, decision, resultado FROM ia").fetchall()
            if "entrada" in [x[1] for x in db.execute("PRAGMA table_info(ia)")]:  # falta si aún corre el bot anterior
                self.ventas_ia = db.execute(bot.COMPARA_VENTAS).fetchall()
            for self.guardadas, hora, valores in db.execute(
                    "SELECT rowid, hora, valores FROM saldos WHERE rowid > ? ORDER BY rowid", (self.guardadas,)):
                self._punto(hora, json.loads(valores))
        finally:
            db.close()

    def actualizar(self):
        self.nuevas = []
        self.error = ""
        try:
            self._leer_log()
            self._leer_db()
        except (OSError, sqlite3.Error, ValueError) as e:
            self.error = str(e)
            return
        if not self.estado:
            return
        self._punto(max(self.estado["ultima"].values()), dict(
            bot.resultados(self.estado["cartera"]), cartera=bot.saldo(self.estado["cartera"])))

    def _punto(self, t, valores):
        for n, curva in self.curvas.items():
            if n in valores and (not curva or t - curva[-1][0] >= 10):
                curva.append((t, valores[n]))

    def en_marcha(self):
        """El bot tiene echado el cerrojo mientras corre: si no se puede coger, está en marcha."""
        try:
            f = open(self.cerrojo, "r+b" if WINDOWS else "rb")
        except OSError:
            return False
        with f:
            try:
                if WINDOWS:
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return True
        return False

    def ventas(self, estrategia):
        return [o for o in self.operaciones if estrategia in ("cartera", o[0])]

    def abiertas(self, estrategia):
        return [p for p in self.estado["cartera"]["posiciones"].values()
                if estrategia in ("cartera", p["estrategia"])] if self.estado else []
