#!/usr/bin/env python3
"""Pruebas de web.py, sobre todo de la entrada. Sin red ni dependencias: py pruebas_web.py"""
import base64
import concurrent.futures
import http.client
import json
import os
import re
import shutil
import smtplib
import socket
import subprocess
import tempfile
import threading
import time
import unittest

import web as W

SECRETO = base64.b32encode(b"12345678901234567890").decode()  # el de los ejemplos de la RFC
MOVIL = "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605.1.15 Version/19.0 Mobile/15E148 Safari/604.1"
T0 = 1_800_000_000


def conf(**k):
    return dict({"usuario": "roberto", "secreto": SECRETO, "firma": base64.b64encode(b"f" * 32).decode(), "host": "bot.casa.ts.net",
                 "correo": {"servidor": "x", "puerto": 465, "usuario": "a@b.es", "clave": "CLAVE-DEL-CORREO", "para": "a@b.es"}}, **k)


def cod(t):
    return W.codigo(SECRETO, int(t // 30))


def leer(ruta):
    with open(ruta, "rb") as f:
        return f.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.a = W.Acceso(os.path.join(self.d, "web.db"), conf())
        self.addCleanup(self.a.db.close)

    def entrar(self, t, codigo=None, usuario="roberto", ip="1.1.1.1", equipo=None):
        return self.a.entrar(usuario, cod(t) if codigo is None else codigo, ip, MOVIL, equipo, t)


class Entrada(Base):
    def test_codigos_de_la_rfc_6238(self):
        for t, c in ((59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"), (1234567890, "89005924"),
                     (2000000000, "69279037"), (20000000000, "65353130")):
            self.assertEqual(cod(t), c[-6:])

    def test_margen_de_un_intervalo(self):
        for desfase, vale in ((0, True), (-30, True), (30, True), (-60, False), (60, False)):
            self.assertEqual(W.paso_de(SECRETO, cod(T0 + desfase), T0) is not None, vale, desfase)
        for malo in ("", "12345", "abcdef", "١٢٣٤٥٦", "1" * 500):
            self.assertIsNone(W.paso_de(SECRETO, malo, T0))

    def test_entra_y_avisa(self):
        token, equipo = self.entrar(T0)
        self.assertTrue(self.a.sesion(token, T0 + 1))
        asunto, texto = self.a.db.execute("SELECT asunto, texto FROM correos").fetchone()
        self.assertEqual(asunto, "Entrada en el panel del bot")
        for x in ("Safari en iPhone", "1.1.1.1", "no se había usado antes", "https://bot.casa.ts.net/#bloquear="):
            self.assertIn(x, texto)
        self.entrar(T0 + 60, equipo=equipo)  # cada entrada, un correo
        self.assertEqual(self.a.db.execute("SELECT COUNT(*) FROM correos").fetchone()[0], 2)
        todo = leer(os.path.join(self.d, "web.db")) + leer(os.path.join(self.d, "web.db-wal"))
        self.assertNotIn(token.encode(), todo)  # solo se guarda la huella

    def test_no_entra(self):
        self.assertIsNone(self.entrar(T0, "000000"))
        self.assertIsNone(self.entrar(T0, usuario="otro"))
        self.assertIsNone(self.entrar(T0, ""))
        self.assertFalse(self.a.db.execute("SELECT 1 FROM sesiones").fetchone())

    def test_cada_codigo_vale_una_vez(self):
        self.assertTrue(self.entrar(T0))
        self.assertIsNone(self.entrar(T0 + 1))
        self.assertIsNone(self.entrar(T0 + 31, cod(T0)))
        self.assertIsNone(self.entrar(T0 + 31, cod(T0 - 30)))  # ni uno anterior
        self.assertTrue(self.entrar(T0 + 31))

    def test_a_la_vez_solo_entra_uno(self):
        with concurrent.futures.ThreadPoolExecutor(20) as p:
            r = list(p.map(lambda i: self.entrar(T0, ip="9.9.9.%d" % i), range(40)))
        self.assertEqual(sum(x is not None for x in r), 1)

    def test_espera_cada_vez_mas(self):
        t = T0
        for i in range(5):
            self.assertIsNone(self.entrar(t + i, "000000", ip="2.2.2.%d" % i))
        self.assertIsNone(self.entrar(t + 60, ip="3.3.3.3"))  # ni con el código bueno, ni desde otra IP
        self.assertIsNone(self.entrar(t + 890, ip="3.3.3.3"))
        self.assertIsNone(self.entrar(t + 910, "000000", ip="3.3.3.4"))
        self.assertIsNone(self.entrar(t + 910 + 1700, ip="3.3.3.3"))  # ahora son 30 minutos
        self.assertTrue(self.entrar(t + 910 + 1810, ip="3.3.3.3"))
        self.assertEqual(self.a.db.execute("SELECT COUNT(*) FROM correos WHERE asunto LIKE 'Fallos%'").fetchone()[0], 1)

    def test_adivinar_probando_sin_parar_no_sale_a_cuenta(self):
        """Un año de alguien que sabe el usuario y prueba en cuanto le dejan, desde mil direcciones."""
        t, probados = T0, 0
        while t < T0 + 365 * 86400:
            hasta = self.a.db.execute("SELECT hasta FROM fallos WHERE clave='extraños'").fetchone()
            t = max(t + 1, hasta[0] if hasta else 0)
            self.assertIsNone(self.entrar(t, "xxxxxx", ip="5.%d.%d.1" % (probados // 250, probados % 250)))
            probados += 1
        self.assertLess(probados * 3 / 1e6, 0.002)  # menos de 2 entre 1000

    def test_un_extraño_no_deja_fuera_al_dueño(self):
        _, equipo = self.entrar(T0)
        for i in range(30):
            self.entrar(T0 + 60 + i, "000000", ip="6.6.6.6")
        self.assertIsNone(self.entrar(T0 + 120, ip="6.6.6.6"))
        self.assertTrue(self.entrar(T0 + 120, ip="6.6.6.6", equipo=equipo))
        self.assertIsNone(self.entrar(T0 + 180, ip="7.7.7.7", equipo="inventado" * 4))

    def test_probar_usuarios_no_frena_al_dueño_y_se_para_por_ip(self):
        for i in range(12):
            self.assertIsNone(self.entrar(T0 + i, usuario="u%d" % i, ip="8.8.8.8"))
        self.assertIsNone(self.entrar(T0 + 20, ip="8.8.8.8"))
        self.assertTrue(self.entrar(T0 + 20, ip="1.2.3.4"))

    def test_la_sesion_caduca(self):
        token, _ = self.entrar(T0)
        self.assertTrue(self.a.sesion(token, T0 + W.DURA_SESION - 1))
        self.assertIsNone(self.a.sesion(token, T0 + W.DURA_SESION + 1))
        for x in (None, "", "x" * 43):
            self.assertIsNone(self.a.sesion(x, T0))

    def test_confirmar(self):
        token, _ = self.entrar(T0)
        self.assertIn("ya se ha usado", self.a.confirmar(cod(T0), token, T0 + 1))
        self.assertIsNone(self.a.confirmar(cod(T0 + 30), token, T0 + 30))
        self.assertIsNone(self.entrar(T0 + 31))  # el código gastado al confirmar tampoco sirve para entrar
        for i in range(5):
            self.assertIn("no es válido", self.a.confirmar("000000", token, T0 + 60 + i))
        self.assertIsNone(self.a.sesion(token, T0 + 70))  # cinco fallos: fuera

    def test_bloquear_desde_el_correo(self):
        token, equipo = self.entrar(T0)
        permiso = re.search(r"#bloquear=(\S+)", self.a.db.execute("SELECT texto FROM correos").fetchone()[0])[1]
        for malo in ("", "1.2", permiso[:-1] + ("0" if permiso[-1] != "0" else "1"), str(int(permiso.split(".")[0]) + 9) + permiso[10:]):
            self.assertFalse(self.a.bloquear(malo, "1.1.1.1", MOVIL, T0))
        self.assertFalse(self.a.bloquear(permiso, "1.1.1.1", MOVIL, T0 + 8 * 86400))
        self.assertTrue(self.a.bloquear(permiso, "1.1.1.1", MOVIL, T0 + 100))
        self.assertIsNone(self.a.sesion(token, T0 + 101))
        self.assertIsNone(self.entrar(T0 + 120, equipo=equipo))
        self.a.desbloquear()
        self.assertTrue(self.entrar(T0 + 180))

    def test_el_navegador_no_escribe_en_el_correo(self):
        self.a.entrar("roberto", cod(T0), "1.1.1.1", "Chrome\r\nBcc: malo@x.es <script>", None, T0)
        self.assertNotIn("malo@x.es", self.a.db.execute("SELECT texto FROM correos").fetchone()[0])


class Correo(Base):
    def test_reintenta_y_no_repite(self):
        self.entrar(T0)
        mandados, falla = [], [True]

        def mandar(c, asunto, texto):
            if falla[0]:
                raise smtplib.SMTPServerDisconnected("caído")
            mandados.append(asunto)
        self.a.repartir(T0 + 1, mandar)
        self.assertIn("caído", self.a.resumen("x")["ultimo_correo"]["fallo"])
        falla[0] = False
        self.a.repartir(T0 + 2, mandar)
        self.assertEqual(mandados, [])  # aún no toca
        self.a.repartir(T0 + 40, mandar)
        self.a.repartir(T0 + 400, mandar)
        self.assertEqual(len(mandados), 1)

    def test_mensaje_de_verdad(self):
        """Contra un servidor SMTP de mentira, sin cifrar: comprueba que exige STARTTLS antes de dar la clave."""
        s = socket.create_server(("127.0.0.1", 0))
        visto = []

        def servir():
            c, _ = s.accept()
            with c, c.makefile("rwb") as f:
                f.write(b"220 x\r\n"), f.flush()
                for linea in f:
                    visto.append(linea)
                    f.write(b"250-x\r\n250 AUTH PLAIN\r\n" if linea[:4].lower() == b"ehlo" else b"502 no\r\n"), f.flush()
        threading.Thread(target=servir, daemon=True).start()
        with self.assertRaises(smtplib.SMTPException):
            W.mandar_correo({"servidor": "127.0.0.1", "puerto": s.getsockname()[1], "usuario": "a@b.es", "clave": "SECRETA", "para": "a@b.es"}, "a", "b")
        s.close()
        self.assertNotIn(b"SECRETA", b"".join(visto))
        self.assertNotIn(base64.b64encode(b"\0a@b.es\0SECRETA"), b"".join(visto))


class Web(Base):
    def setUp(self):
        super().setUp()
        self.bot = os.path.join(self.d, "bot")
        os.makedirs(os.path.join(self.bot, "ia"))
        with open(os.path.join(self.bot, "ia", ".env"), "w") as f:
            f.write("OPENAI_API_KEY=sk-SECRETO-DE-OPENAI\n")
        self.mandados = []
        self.viejo, W.mandar_correo = W.mandar_correo, lambda *x: self.mandados.append(x)
        self.s = W.Servidor(conf(), self.bot, 0, self.d)
        for x in (self.s.serve_forever, self.s.cartero):
            threading.Thread(target=x, daemon=True).start()
        self.puerto, self.host = self.s.server_address[1], "bot.casa.ts.net"
        self.addCleanup(self.cerrar)

    def cerrar(self):
        self.s.shutdown()
        self.s.server_close()
        W.mandar_correo = self.viejo

    def pedir(self, metodo, ruta, cuerpo=None, galletas="", **cab):
        c = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=10)
        h = {"Host": self.host, "Cookie": galletas, "User-Agent": MOVIL}
        if metodo == "POST":
            h.update({"Origin": "https://" + self.host, "Content-Type": "application/json"})
        h.update({k.replace("_", "-"): v for k, v in cab.items()})
        c.request(metodo, ruta, None if cuerpo is None else cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo),
                  {k: v for k, v in h.items() if v is not None})
        r = c.getresponse()
        datos = r.read()
        c.close()
        return r, datos

    def dentro(self):
        r, _ = self.pedir("POST", "/api/entrar", {"usuario": "Roberto ", "codigo": cod(time.time())}, X_Forwarded_For="1.1.1.1, 80.20.1.2")
        self.assertEqual(r.status, 200)
        g = [x for x in r.headers.get_all("Set-Cookie")]
        for x in g:
            for y in ("__Host-", "Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
                self.assertIn(y, x)
        return "; ".join(x.split(";")[0] for x in g)

    def test_sin_entrar_no_se_ve_nada(self):
        for ruta in ("estado", "registro", "cambios", "cambios?cual=ahora", "acceso"):
            r, d = self.pedir("GET", "/api/" + ruta)
            self.assertEqual((r.status, json.loads(d)), (401, {"error": "entrar"}), ruta)
        for ruta in ("salir", "echar", "freno", "bot"):
            self.assertEqual(self.pedir("POST", "/api/" + ruta, {"puesto": True})[0].status, 401, ruta)
        self.assertFalse(os.path.exists(self.s.vista.freno))
        self.assertEqual(self.pedir("GET", "/api/estado", galletas="__Host-sesion=" + "a" * 43)[0].status, 401)

    def test_archivos(self):
        for ruta in ("/", "/app.js", "/estilo.css", "/app.webmanifest", "/icono-192.png"):
            r, _ = self.pedir("GET", ruta)
            self.assertEqual(r.status, 200, ruta)
            self.assertIn("default-src 'none'", r.headers["Content-Security-Policy"])
        for ruta in ("/index.html", "/../web.py", "/%2e%2e/web.py", "/..%5cia%5c.env", "/ia/.env", "/acceso/web.json", "/web.py", "/.git/config", "/api"):
            self.assertEqual(self.pedir("GET", ruta)[0].status, 404, ruta)
        html = self.pedir("GET", "/")[1].decode()
        self.assertFalse(re.search(r"<script(?! src=)|style=| on\w+=|https?://", html))

    def test_solo_desde_su_pagina(self):
        c = {"usuario": "roberto", "codigo": cod(time.time())}
        for cab, estado in (({"Origin": "https://malo.es"}, 403), ({"Origin": None}, 403), ({"Origin": "null"}, 403), ({"Origin": "http://bot.casa.ts.net"}, 403),
                            ({"Content_Type": "text/plain"}, 415), ({"Host": "malo.es", "Origin": "https://malo.es"}, 421)):
            self.assertEqual(self.pedir("POST", "/api/entrar", c, **cab)[0].status, estado, cab)
        self.assertEqual(self.pedir("GET", "/", Host="malo.es")[0].status, 421)
        self.assertEqual(self.pedir("GET", "/api/entrar?usuario=roberto&codigo=" + c["codigo"])[0].status, 401)
        g = self.dentro()
        self.assertEqual(self.pedir("POST", "/api/freno", {"puesto": True}, g, Origin="https://malo.es")[0].status, 403)
        self.assertFalse(os.path.exists(self.s.vista.freno))

    def test_entrada_completa(self):
        g = self.dentro()
        r, d = self.pedir("GET", "/api/estado", galletas=g)
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(d)["hay"], False)
        x = json.loads(self.pedir("GET", "/api/acceso", galletas=g)[1])
        self.assertEqual((x["sesiones"][0]["ip"], x["sesiones"][0]["equipo"], x["sesiones"][0]["esta"]), ("80.20.1.2", "Safari en iPhone", True))
        for _ in range(100):
            if self.mandados:
                break
            time.sleep(0.05)
        self.assertIn("80.20.1.2", self.mandados[0][2])
        self.assertEqual(self.pedir("POST", "/api/salir", {}, g)[0].status, 200)
        self.assertEqual(self.pedir("GET", "/api/estado", galletas=g)[0].status, 401)

    def test_freno_parar_y_arrancar(self):
        os.environ["BOT_SERVICIO"] = "1"
        self.addCleanup(os.environ.pop, "BOT_SERVICIO")
        g, v, t = self.dentro(), self.s.vista, time.time()
        self.assertEqual(self.pedir("POST", "/api/freno", {"puesto": True}, g)[0].status, 200)
        self.assertTrue(os.path.exists(v.freno))
        for x in ({"puesto": "no"}, {"puesto": False, "codigo": "000000"}):
            self.assertEqual(self.pedir("POST", "/api/freno", x, g)[0].status, 403, x)
        self.assertTrue(os.path.exists(v.freno))
        self.assertEqual(self.pedir("POST", "/api/bot", {"puesto": True}, g)[0].status, 403)
        self.assertFalse(os.path.exists(v.arrancar))
        with self.s.acceso.db:  # como si el código de la entrada fuera de hace rato
            self.s.acceso.poner("ultimo_paso", int(t // 30) - 2)
        self.assertEqual(self.pedir("POST", "/api/freno", {"puesto": False, "codigo": cod(time.time())}, g)[0].status, 200)
        self.assertFalse(os.path.exists(v.freno))
        with self.s.acceso.db:
            self.s.acceso.poner("ultimo_paso", int(t // 30) - 2)
        self.assertEqual(self.pedir("POST", "/api/bot", {"puesto": True, "codigo": cod(time.time())}, g)[0].status, 200)
        self.assertTrue(os.path.exists(v.arrancar))

    def test_nunca_salen_los_secretos(self):
        g, todo = self.dentro(), b""
        for ruta in ("/", "/api/estado", "/api/estado?modo=con", "/api/registro", "/api/acceso", "/api/cambios", "/api/cambios?cual=ahora"):
            todo += self.pedir("GET", ruta, galletas=g)[1]
        for x in (SECRETO, "SECRETO-DE-OPENAI", "CLAVE-DEL-CORREO", conf()["firma"]):
            self.assertNotIn(x.encode(), todo)

    def test_basura(self):
        self.assertEqual(self.pedir("POST", "/api/entrar", b"x" * 5000)[0].status, 413)
        for x in (b"[1]", b"{", b"\xff\xfe", b'{"usuario": {"a": 1}, "codigo": 123456}'):
            self.assertIn(self.pedir("POST", "/api/entrar", x)[0].status, (400, 401), x)
        self.assertEqual(self.pedir("POST", "/api/entrar", b"{}", Content_Length="-5")[0].status, 413)
        self.assertEqual(self.pedir("DELETE", "/api/estado")[0].status, 501)
        g = self.dentro()
        for x in ("modo=../x&estrategia=zz&rango=-1", "rango=99999999999", "modo=con&modo=sin", "estrategia=%00"):
            self.assertEqual(self.pedir("GET", "/api/estado?" + x, galletas=g)[0].status, 200, x)
        for x in ("--output=/tmp/x", "HEAD", "..", "ahora;ls", "abc", "%0aabcdef1"):
            self.assertEqual(self.pedir("GET", "/api/cambios?cual=" + x, galletas=g)[0].status, 400, x)

    def test_un_cuerpo_rechazado_no_se_lee_como_otra_peticion(self):
        c = socket.create_connection(("127.0.0.1", self.puerto), timeout=5)
        dentro = b"GET /app.js HTTP/1.1\r\nHost: bot.casa.ts.net\r\n\r\n"
        c.sendall(b"POST /api/entrar HTTP/1.1\r\nHost: bot.casa.ts.net\r\nOrigin: https://malo.es\r\nContent-Length: %d\r\n\r\n" % len(dentro) + dentro)
        r = b""
        while True:
            x = c.recv(65536)
            if not x:
                break
            r += x
        c.close()
        self.assertEqual(r.count(b"HTTP/1.1"), 1)

    def test_conexiones_lentas_no_la_tumban(self):
        lentas = [socket.create_connection(("127.0.0.1", self.puerto)) for _ in range(60)]
        for x in lentas:
            x.sendall(b"GET / HTTP/1.1\r\nHost: ")
        self.assertEqual(self.pedir("GET", "/")[0].status, 200)
        for x in lentas:
            x.close()

    def test_solo_escucha_en_este_ordenador(self):
        self.assertEqual(self.s.server_address[0], "127.0.0.1")
        with self.assertRaises(OSError):
            socket.create_connection((socket.gethostbyname(socket.gethostname()) if not socket.gethostbyname(socket.gethostname()).startswith("127.")
                                      else "192.0.2.1", self.puerto), timeout=1)


@unittest.skipUnless(shutil.which("git"), "sin git")
class Git(Base):
    def g(self, *o):
        subprocess.run(["git", "-C", self.r, "-c", "user.name=x", "-c", "user.email=x@x", "-c", "commit.gpgsign=false", *o], check=True, capture_output=True)

    def escribir(self, nombre, texto):
        with open(os.path.join(self.r, nombre), "w", newline="") as f:
            f.write(texto)

    def test_historial_y_cambios(self):
        self.r = os.path.join(self.d, "origen")
        os.mkdir(self.r)
        self.g("init", "-q", "-b", "main")
        self.escribir("a.py", "uno\ndos\n")
        self.escribir(".gitignore", ".env\n")
        self.g("add", "-A"), self.g("commit", "-qm", "Primero")
        paquete = os.path.join(self.d, "p.bundle")
        self.g("bundle", "create", paquete, "main")
        otro = os.path.join(self.d, "pc")
        os.mkdir(otro)
        shutil.copy(paquete, os.path.join(otro, "historial.bundle"))
        with open(os.path.join(otro, "a.py"), "w") as f:
            f.write("uno\nTRES\n")
        c = W.Cambios(otro)
        self.assertEqual(c.poner_al_dia(), "historial actualizado")
        self.assertEqual(leer(os.path.join(otro, "a.py")).split(), [b"uno", b"TRES"])  # los archivos no se tocan
        self.assertEqual(c.poner_al_dia(), "al día")
        x = c.lista()
        self.assertEqual([y["titulo"] for y in x["cambios"]], ["Primero"])
        self.assertEqual(x["sin_guardar"], 2)  # a.py cambiado y .gitignore que falta
        d = {y["archivo"]: y for y in c.uno("ahora")["archivos"]}
        self.assertEqual((d["a.py"]["mas"], d["a.py"]["menos"]), (1, 1))
        self.escribir("a.py", "uno\n<b>dos</b>\nñandú\n")
        self.g("commit", "-qam", "Segundo\n\nCon explicación")
        self.g("bundle", "create", os.path.join(otro, "historial.bundle"), "main")
        self.assertEqual(c.poner_al_dia(), "historial actualizado")
        x = c.lista()["cambios"]
        self.assertEqual((x[0]["titulo"], x[0]["cuerpo"], x[0]["mas"], x[0]["menos"]), ("Segundo", "Con explicación", 2, 1))
        self.assertIn("+ñandú", c.uno(x[0]["id"])["archivos"][0]["lineas"])
        subprocess.run(["git", "-C", otro, "-c", "user.name=x", "-c", "user.email=x@x", "-c", "commit.gpgsign=false", "commit", "-qam", "Suyo"], check=True, capture_output=True)
        self.escribir("a.py", "x\n")
        self.g("commit", "-qam", "Tercero")
        self.g("bundle", "create", os.path.join(otro, "historial.bundle"), "main")
        self.assertIn("no toco nada", c.poner_al_dia())
        fuera = os.path.join(self.d, "escrito")
        for malo in ("--output=" + fuera, "HEAD", "HEAD:a.py", "main", "", x[0]["id"] + " --stat"):
            with self.assertRaises(ValueError):
                c.uno(malo)
        self.assertFalse(os.path.exists(fuera))
        self.assertEqual(c.lista()["cambios"][0]["titulo"], "Suyo")


if __name__ == "__main__":
    unittest.main()
