#!/usr/bin/env python3
"""
Informe completo del bot de papel. Un solo comando lo regenera todo:

  py informe.py                 con los datos vivos de esta carpeta (en Mac: python3 informe.py)
  py informe.py --datos RUTA    con otra carpeta de datos, por ejemplo auditoria/datos
  py informe.py --salida F.md   además lo guarda en un archivo
  py informe.py --prueba-final H4   gasta la prueba final de una hipótesis: solo se puede una vez

Solo lee: copia cada base en memoria antes de mirarla. No usa la red. Sin dependencias.
Todos los sorteos usan la misma semilla: dos ejecuciones con los mismos datos dan lo mismo.
"""
from __future__ import annotations

import bisect
import collections
import contextlib
import glob
import io
import json
import math
import os
import random
import re
import sqlite3
import statistics as st
import sys
import time
import urllib.parse

import bot_papel as bot

SEMILLA, REMUESTREOS = 20261228, 5000
AQUI = os.path.dirname(os.path.abspath(__file__))

# Lo que hay que cumplir para decir «ventaja probada en papel»
CRITERIOS = dict(operaciones=300, dias=56, profit_factor=1.3, caida=0.15)

# Costes de cada escenario. "normal" es lo que cobra el simulador.
ESCENARIOS = {
    "normal": {},
    "costes x2": dict(comision=2, slippage=2, red=2),
    "liquidez a la mitad": dict(liq=0.5),
    "costes x2 y media liquidez": dict(comision=2, slippage=2, red=2, liq=0.5),
    "pesimista (propina Jito 0,30 $, 20 % de fallos, 2 % más de deslizamiento)": dict(red=7.2, extra=0.02),
}


# ---------------------------------------------------------------- lectura
def abrir(ruta):
    """Copia en memoria: así no estorba al bot y no toca el original."""
    origen = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(os.path.abspath(ruta).replace("\\", "/"), safe="/:"), uri=True, timeout=10)
    copia = sqlite3.connect(":memory:")
    origen.backup(copia)
    origen.close()
    return copia


def tablas(db):
    return {x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def columnas(db, tabla):
    return [x[1] for x in db.execute("PRAGMA table_info(%s)" % tabla)]


def buscar_bases(carpeta):
    vistas = []
    for patron in ("bot_papel*.db", "*/bot_papel*.db", "*/*/bot_papel*.db"):
        vistas += [r for r in sorted(glob.glob(os.path.join(carpeta, patron))) if "auditoria" not in os.path.relpath(r, carpeta)]
    return vistas


def leer(carpeta):
    """[{ruta, con_ia, estado, ops, saldos, ia}] de cada cartera, viva o archivada."""
    carteras = []
    for ruta in buscar_bases(carpeta):
        db = abrir(ruta)
        if "estado" not in tablas(db):
            continue
        fila = db.execute("SELECT valor FROM estado WHERE clave='motor'").fetchone()
        if not fila:
            continue
        e, ops = json.loads(fila[0]), []
        nuevas = set(columnas(db, "operaciones"))
        extra = [c for c in ("modelo", "precio_entrada", "precio_salida", "liq_entrada", "liq_salida", "maximo") if c in nuevas]
        for x in db.execute("SELECT estrategia, simbolo, mint, entrada, salida, coste, recibido, motivo, traza%s FROM operaciones "
                            "ORDER BY salida" % "".join(", " + c for c in extra)):
            o = dict(zip(("estrategia", "simbolo", "mint", "entrada", "salida", "coste", "recibido", "motivo", "traza", *extra), x))
            ops.append(completar(o))
        nombre = os.path.relpath(ruta, carpeta).replace("\\", "/")
        con_ia = nombre.split("/")[-2].startswith("ia") if "/" in nombre else False
        carteras.append(dict(
            nombre=nombre, con_ia=con_ia, estado=e, ops=ops,
            saldos=[(h, json.loads(v)) for h, v in db.execute("SELECT hora, valores FROM saldos ORDER BY hora")],
            ia=leer_ia(db), seguidas=leer_seguidas(db)))
        for o in ops:
            o["con_ia"], o["cartera"] = con_ia, nombre
    return carteras


def completar(o):
    """Añade lo que hace falta para recalcular la venta. En las antiguas sale del texto de la operación."""
    t = o["traza"] or ""
    x, m = re.search(r"precio ([+-]\d+)%", t), re.search(r"máximo ([+-]\d+)%", t)
    liq, sol = re.search(r"liquidez (\d+)", t), re.match(r"([\d.]+) SOL", t)
    o["ret"] = o["recibido"] / o["coste"] - 1
    if o.get("precio_entrada"):
        o["ratio"], o["max"] = o["precio_salida"] / o["precio_entrada"], o["maximo"] / o["precio_entrada"]
        o["liq"], o["liq_fin"] = o["liq_entrada"], o["liq_salida"]
    else:
        o["ratio"] = 1 + int(x[1]) / 100 if x else None
        o["max"] = 1 + int(m[1]) / 100 if m else None
        o["liq"] = float(liq[1]) if liq else 2 * (30 + float(sol[1])) * 58.5 if sol else None  # la curva empieza con 30 SOL virtuales
        o["liq_fin"] = o["liq"] * math.sqrt(o["ratio"]) if o["liq"] and o["ratio"] else None  # producto constante
    r = re.search(r"([\d.]+) compras por venta", t)
    v, e = re.search(r"volumen 1 h (\d+)", t), re.search(r"([\d.]+) h de mercado", t)
    o["ratio_compras"], o["vol"] = float(r[1]) if r else None, float(v[1]) if v else None
    o["edad_h"] = float(e[1]) if e else None
    return o


def leer_ia(db):
    if "ia" not in tablas(db):
        return []
    c = [x for x in ("hora", "estrategia", "simbolo", "mint", "decision", "probabilidad", "resultado", "maximo", "salida") if x in columnas(db, "ia")]
    return [dict(zip(c, x)) for x in db.execute("SELECT %s FROM ia ORDER BY hora" % ", ".join(c))]


def leer_seguidas(db):
    return db.execute("SELECT etapa, motivo, resultado, maximo, salida, hora FROM seguidas").fetchall() if "seguidas" in tablas(db) else []


# ---------------------------------------------------------------- cálculo
def recalcular(o, comision=1, slippage=1, red=1, liq=1, extra=0.0):
    """Resultado en tanto por uno de una operación con otros costes. None si no guardaba lo necesario."""
    if not o.get("ratio") or not o.get("liq"):
        return None
    f = bot.reglas(o["estrategia"])
    usd, r = o["coste"] - bot.RED, bot.RED * red
    c0, r0 = bot.COMISION, bot.RED
    try:
        bot.COMISION, bot.RED = c0 * comision, r
        s = f["slippage"] * slippage + extra
        tokens = bot.comprar_tokens(usd, 1.0, o["liq"] * liq, s)
        recibido = bot.valor_venta(tokens, o["ratio"], o["liq_fin"] * liq, s)
    finally:
        bot.COMISION, bot.RED = c0, r0
    if o["motivo"].startswith("desaparecida"):
        recibido = 0.0
    elif o["motivo"] == "migró de mercado":
        recibido *= 1 - bot.CASTIGO_MIGRACION
    return recibido / (usd + r) - 1


def bootstrap(grupos, n=REMUESTREOS, azar=None):
    """IC 95 % de la media. Remuestrea monedas enteras: dos compras de la misma no son dos pruebas."""
    azar = azar or random.Random(SEMILLA)
    grupos = [g for g in grupos if g]
    if len(grupos) < 3:
        return None
    medias = []
    for _ in range(n):
        s = [x for g in azar.choices(grupos, k=len(grupos)) for x in g]
        medias.append(sum(s) / len(s))
    medias.sort()
    return medias[int(n * 0.025)], medias[int(n * 0.975)]


def por_moneda(ops, valor=lambda o: o["ret"]):
    g = collections.defaultdict(list)
    for o in ops:
        g[o["mint"]].append(valor(o))
    return list(g.values())


def caida_maxima(valores):
    maximo, peor = -math.inf, 0.0
    for v in valores:
        maximo = max(maximo, v)
        peor = max(peor, 1 - v / maximo if maximo > 0 else 1.0)
    return peor


def metricas(ops):
    r = [o["ret"] for o in ops]
    gana, pierde = [x for x in r if x > 0], [x for x in r if x <= 0]
    racha = peor = 0
    for o in sorted(ops, key=lambda o: o["salida"]):
        racha = racha + 1 if o["ret"] <= 0 else 0
        peor = max(peor, racha)
    en_dolares = [o["recibido"] - o["coste"] for o in ops]
    perdido = -sum(x for x in en_dolares if x < 0)
    return dict(
        n=len(r), monedas=len({o["mint"] for o in ops}), media=st.mean(r), mediana=st.median(r), acierto=len(gana) / len(r),
        gana=st.mean(gana) if gana else 0.0, pierde=st.mean(pierde) if pierde else 0.0, dolares=sum(en_dolares),
        pf=sum(x for x in en_dolares if x > 0) / perdido if perdido else math.inf, racha=peor,
        minutos=st.median((o["salida"] - o["entrada"]) / 60 for o in ops), ic=bootstrap(por_moneda(ops)))


def pct(x, signo=True):
    return "—" if x is None else ("%+.1f %%" if signo else "%.0f %%") % (100 * x)


def ic(x):
    return "pocas monedas" if x is None else "%s a %s" % (pct(x[0]), pct(x[1]))


def tabla(cabecera, filas):
    print("| " + " | ".join(cabecera) + " |")
    print("|" + "---|" * len(cabecera))
    for f in filas:
        print("| " + " | ".join(str(x) for x in f) + " |")
    print()


# ---------------------------------------------------------------- apartados
def apartado_carteras(carteras):
    print("## 1. Carteras y cuadre contable\n")
    filas = []
    for c in carteras:
        k = c["estado"]["cartera"]
        pnl = sum(o["recibido"] - o["coste"] for o in c["ops"])
        ia = c["estado"].get("gasto_ia", {}).get("total", 0.0)
        abierto = sum(p["coste"] for p in k["posiciones"].values())
        esperado = bot.CAPITAL + pnl - ia - abierto
        saldos = [v["cartera"] for _, v in c["saldos"]] + [bot.saldo(k)]
        filas.append((c["nombre"], "%.2f $" % bot.saldo(k), len(c["ops"]), len(k["posiciones"]), "%+.2f $" % pnl, "%.4f $" % ia,
                      pct(-caida_maxima(saldos)), "SÍ" if abs(esperado - k["efectivo"]) < 0.005 else "NO: %.4f" % (esperado - k["efectivo"])))
    tabla(("Cartera", "Saldo", "Ventas", "Abiertas", "Ganado en ventas", "Gasto IA", "Peor caída", "¿Cuadra?"), filas)
    print("Cuadre: 200 $ + ventas - gasto de IA - puesto en abiertas = efectivo. Las abiertas valen lo que darían al venderlas ahora.\n")


def apartado_metricas(ops):
    print("## 2. Resultado neto por operación\n")
    grupos = [("Todas", ops)]
    grupos += [("Sin IA", [o for o in ops if not o["con_ia"]]), ("Con IA", [o for o in ops if o["con_ia"]])]
    grupos += [(e.capitalize(), [o for o in ops if o["estrategia"] == e]) for e in bot.ESTRATEGIAS]
    filas = []
    for nombre, g in grupos:
        if g:
            m = metricas(g)
            filas.append((nombre, m["n"], m["monedas"], pct(m["media"]), ic(m["ic"]), pct(m["mediana"]), pct(m["acierto"], False),
                          pct(m["gana"]), pct(m["pierde"]), "%.2f" % m["pf"], m["racha"], "%.0f min" % m["minutos"], "%+.2f $" % m["dolares"]))
    tabla(("Grupo", "Ventas", "Monedas", "Media neta", "IC 95 %", "Mediana", "Acierto", "Ganan", "Pierden", "Profit factor", "Peor racha", "Duración", "Total"), filas)
    print("### Sin las mejores operaciones\n")
    filas = []
    for nombre, g in grupos:
        if len(g) > 5:
            r = sorted((o["ret"] for o in g), reverse=True)
            filas.append((nombre, *[pct(st.mean(r[k:])) for k in (0, 1, 3, 5)]))
    tabla(("Grupo", "Todas", "Sin la mejor", "Sin las 3 mejores", "Sin las 5 mejores"), filas)


def apartado_referencias(carteras, ops):
    print("## 3. Comparación con no hacer nada, mantener SOL y comprar al azar\n")
    filas = [("No operar", "0,0 %", "—", "—")]
    precios = sorted((h, v["sol"]) for c in carteras for h, v in c["saldos"] if v.get("sol"))
    filas.append(("Mantener SOL", pct(precios[-1][1] / precios[0][1] - 1) if len(precios) > 1 else "SIN DATOS: el precio de SOL se guarda desde esta versión", "—", "—"))
    vistas, azar = set(), collections.defaultdict(list)
    for c in carteras:
        for etapa, motivo, r, _, _, hora in c["seguidas"]:
            if (hora, motivo, r) not in vistas:  # las dos carteras apuntan las mismas
                vistas.add((hora, motivo, r))
                azar[etapa, motivo == "SÍ"].append(r)
    for etapa, nombre in (("90s", "a los 90 segundos"), ("5min", "a los 5 minutos")):
        for si, texto in ((True, "Las que pasan el filtro"), (False, "Las que el filtro rechaza")):
            r = azar[etapa, si]
            if r:
                filas.append(("%s %s" % (texto, nombre), pct(st.mean(r)), ic(bootstrap([[x] for x in r])), len(r)))
    tabla(("Alternativa", "Media neta por compra", "IC 95 %", "Monedas"), filas)
    print("Las de monedas nuevas son compras imaginarias de 10 $ con las mismas reglas de venta y los mismos costes.\n")


def apartado_desglose(ops):
    print("## 4. Desglose\n")

    def corte(valor, cortes, unidad):
        def f(o):
            x = valor(o)
            if x is None:
                return None
            previo = None
            for k in cortes:
                if x < k:
                    return ("menos de %s%s" if previo is None else "%s a %%s%%s" % previo) % (k, unidad)
                previo = k
            return "%s%s o más" % (cortes[-1], unidad)
        return f

    ejes = (("Motivo de salida", lambda o: o["motivo"].split(":")[0]),
            ("Hora de compra", lambda o: "%02d h" % time.localtime(o["entrada"]).tm_hour),
            ("Edad (tendencia)", corte(lambda o: o["edad_h"], (6, 12), " h")),
            ("Liquidez", corte(lambda o: o["liq"], (10_000, 45_000), " $")),
            ("Volumen 1 h / liquidez (tendencia)", corte(lambda o: o["vol"] / o["liq"] if o["vol"] and o["liq"] else None, (1, 2.3), "")))
    for titulo, f in ejes:
        g = collections.defaultdict(list)
        for o in ops:
            g[f(o)].append(o)
        g.pop(None, None)
        tabla((titulo, "Ventas", "Media neta", "Acierto", "Total"), [
            (k, len(v), pct(st.mean(o["ret"] for o in v)), pct(sum(o["ret"] > 0 for o in v) / len(v), False),
             "%+.2f $" % sum(o["recibido"] - o["coste"] for o in v)) for k, v in sorted(g.items(), key=lambda kv: -len(kv[1]))])
    print("Con tan pocas ventas por casilla, estos cortes solo sirven para proponer hipótesis, no para elegir reglas.\n")


def apartado_estres(ops):
    print("## 5. Estrés de costes\n")
    con = [o for o in ops if recalcular(o) is not None]
    dif = [abs(recalcular(o) - o["ret"]) for o in con]
    print("Recalculadas %d de %d ventas con la fórmula del pool. Diferencia media con lo apuntado: %.2f puntos.\n" % (
        len(con), len(ops), 100 * st.mean(dif) if dif else 0))
    if not con:
        return
    grupos = [("Todas", con)] + [(e.capitalize(), [o for o in con if o["estrategia"] == e]) for e in bot.ESTRATEGIAS]
    grupos = [g for g in grupos if g[1]]
    tabla(("Escenario", *[g[0] for g in grupos]), [
        (n, *[pct(st.mean(recalcular(o, **k) for o in g)) for _, g in grupos]) for n, k in ESCENARIOS.items()])
    print("### Cuánto pesa el tamaño: ida y vuelta sin que el precio se mueva\n")
    filas = []
    for usd in (2, 5, 10, 15, 50):
        fila = ["%d $" % usd]
        for e, liq in (("tendencia", 40_000), ("paciente", 4_500)):
            s = bot.reglas(e)["slippage"]
            fila.append(pct(bot.valor_venta(bot.comprar_tokens(usd, 1.0, liq, s), 1.0, liq, s) / (usd + bot.RED) - 1))
        filas.append(fila)
    tabla(("Compra", "Tendencia (40.000 $ de liquidez)", "Recién creada (4.500 $)"), filas)


def montecarlo(ret, fraccion, n_ops, pruebas=2000, tope_dia=None, devuelve=None, por_dia=20, azar=None):
    """Reparte al azar los resultados vistos. tope_dia: al ganar eso en el día, para. Con «devuelve», no para ahí:
    para cuando desde el máximo del día pierde esa parte. Devuelve (saldo final mediano, caída p95, prob. de perder el 50 %)."""
    azar = azar or random.Random(SEMILLA)
    finales, caidas, ruina = [], [], 0
    for _ in range(pruebas):
        s = maximo = inicio = alto = 1.0
        peor, parado = 0.0, False
        for i in range(n_ops):
            if i % por_dia == 0:
                inicio, alto, parado = s, s, False
            if parado:
                continue
            s += s * fraccion * azar.choice(ret)
            maximo = max(maximo, s)
            peor = max(peor, 1 - s / maximo)
            alto = max(alto, s)
            if tope_dia and alto >= inicio * (1 + tope_dia) and (not devuelve or s <= alto * (1 - devuelve)):
                parado = True
        finales.append(s)
        caidas.append(peor)
        ruina += peor >= 0.5
    caidas.sort()
    return st.median(finales), caidas[int(0.95 * pruebas)], ruina / pruebas


def apartado_objetivos(ops):
    print("### Objetivo fijo, con el máximo apuntado de cada venta (orientativo)\n")
    con = [o for o in ops if recalcular(o) is not None and o.get("max")]
    if not con:
        return

    def con_objetivo(o, t):
        if o["max"] < 1 + t:
            return recalcular(o)
        return recalcular(dict(o, ratio=1 + t, liq_fin=o["liq"] * math.sqrt(1 + t), motivo="objetivo"))
    grupos = [("Todas", con)] + [(e.capitalize(), [o for o in con if o["estrategia"] == e]) for e in bot.ESTRATEGIAS]
    grupos = [g for g in grupos if len(g[1]) > 2]
    filas = [("Lo que pasó", *[pct(st.mean(recalcular(o) for o in g)) for _, g in grupos])]
    for t in (0.10, 0.15, 0.20, 0.25, 0.30, 0.45, 0.75):
        filas.append(("+%.0f %%" % (100 * t), *["%s (%d llegan)" % (pct(st.mean(con_objetivo(o, t) for o in g)), sum(o["max"] >= 1 + t for o in g)) for _, g in grupos]))
    tabla(("Objetivo", *[g[0] for g in grupos]), filas)
    print("Supone que se vende justo en el objetivo, así que es optimista. Con los recorridos del laboratorio ya no hará falta suponerlo.\n")


def apartado_riesgo(ops):
    print("## 6. Tamaño, caída y ruina (Monte Carlo del orden)\n")
    r = [o["ret"] for o in ops]
    if len(r) < 10:
        print("Faltan ventas.\n")
        return
    centrado = [x - st.mean(r) for x in r]
    filas = []
    for f in (0.01, 0.025, 0.05, 0.075, 0.10):
        a, b = montecarlo(r, f, 300), montecarlo(centrado, f, 300)
        filas.append(("%.1f %% (%.0f $)" % (100 * f, f * bot.CAPITAL), pct(a[0] - 1), pct(-a[1]), pct(a[2], False), pct(-b[1]), pct(b[2], False)))
    tabla(("Por compra", "Final mediano tras 300", "Caída p95", "Prob. de caer un 50 %", "Caída p95 sin ventaja ni desventaja", "Prob. de caer un 50 % así"), filas)
    print("Las dos últimas columnas quitan la media: miden solo la suerte, suponiendo que el sistema ni gana ni pierde.\n")
    print("### Parar al ganar un 15 % en el día\n")
    filas = []
    for nombre, x in (("Resultados vistos", r), ("Si la media fuera cero", centrado), ("Si ganara un 3 % de media", [y + 0.03 for y in centrado])):
        filas.append((nombre, *[pct(montecarlo(x, f, 300, tope_dia=t, devuelve=v)[0] - 1) for f, t, v in (
            (0.075, None, None), (0.075, 0.15, None), (0.075, 0.10, 0.05), (bot.RIESGO_OPERACION, None, None), (bot.RIESGO_OPERACION, 0.15, None))]))
    tabla(("Supuesto, con 20 compras al día", "7,5 % por compra, sin parar", "Parar al +15 %", "Tras +10 %, parar si devuelve un 5 %",
           "%.1f %% por compra, sin parar" % (100 * bot.RIESGO_OPERACION), "Parar al +15 %"), filas)
    print("Parar al ganar no cambia si cada compra es buena o mala: con ventaja quita algo de ganancia y sin ventaja quita algo de pérdida.\n")


def apartado_filtros(carteras):
    print("## 7. Filtros: pérdidas evitadas y ganadoras descartadas\n")
    vistas, g = set(), collections.defaultdict(list)
    for c in carteras:
        for etapa, motivo, r, maximo, _, hora in c["seguidas"]:
            if (hora, motivo, r) not in vistas:
                vistas.add((hora, motivo, r))
                g[motivo, etapa].append(r)
    filas = []
    for (motivo, etapa), r in sorted(g.items(), key=lambda kv: -len(kv[1])):
        filas.append((motivo if motivo != "SÍ" else "**pasa el filtro**", etapa, len(r), pct(st.mean(r)), sum(x > 0 for x in r),
                      "%+.0f $" % (-10 * sum(x for x in r if x < 0)), "%.0f $" % (10 * sum(x for x in r if x > 0))))
    tabla(("Motivo", "Etapa", "Seguidas", "Media neta", "Habrían ganado", "Pérdida evitada (10 $ cada una)", "Ganancia descartada"), filas)


def apartado_ia(carteras):
    print("## 8. ¿Aporta algo la IA?\n")
    filas = [x for c in carteras if c["con_ia"] for x in c["ia"]]
    gasto = sum(c["estado"].get("gasto_ia", {}).get("total", 0.0) for c in carteras)
    if not filas:
        print("Sin consultas terminadas.\n")
        return
    si, no = [x["resultado"] for x in filas if x["decision"] != "no"], [x["resultado"] for x in filas if x["decision"] == "no"]
    tabla(("Dijo", "Monedas", "Media neta al comprarlas", "Ganan"), [
        (n, len(v), pct(st.mean(v)) if v else "—", sum(x > 0 for x in v)) for n, v in (("SÍ", si), ("NO", no), ("Todas (sin IA)", si + no))])
    p = [(x["probabilidad"], x["resultado"] > 0) for x in filas if x["probabilidad"] is not None]
    if len(p) > 3:
        brier = st.mean((a / 100 - b) ** 2 for a, b in p)
        base = st.mean(b for _, b in p)
        print("Error de sus probabilidades (Brier): %.3f. Decir siempre %.0f %% daría %.3f. Cuanto menor, mejor.\n" % (
            brier, 100 * base, st.mean((base - b) ** 2 for _, b in p)))
    print("Gasto de API: %.4f $ en %d consultas terminadas. Mismas monedas, mismo instante y mismo importe para las dos opciones.\n" % (gasto, len(filas)))
    if min(len(si), len(no)) < 50:
        print("**Muestra insuficiente**: %d de 50 síes y %d de 50 noes. No se puede decir si aporta.\n" % (len(si), len(no)))


# ---------------------------------------------------------------- laboratorio: precios guardados segundo a segundo
def repetir(camino, estrategia, reglas=None, retraso=0.0, usd=15.0, **costes):
    """Repite una compra sobre el camino de precios guardado [(hora, precio, liquidez)]; el primero es el de la señal.
    Solo se apuntó cuando cambiaba, así que cada precio vale hasta el siguiente. Compra y vende «retraso» segundos
    después de cada decisión, con un mínimo de 2: lo que tarda el bot en volver a leer. Nunca usa precios futuros
    para decidir. Devuelve el resultado en tanto por uno, o None si la compra se habría cancelado o falta recorrido."""
    f, espera = dict(bot.reglas(estrategia), **(reglas or {})), max(retraso, bot.CICLO_NUEVA)
    if len(camino) < 2 or camino[-1][0] < camino[0][0] + espera:
        return None
    horas = [x[0] for x in camino]
    en = lambda t: camino[max(0, bisect.bisect_right(horas, t + 1e-6) - 1)]
    t0 = camino[0][0] + espera
    _, entrada, liq0 = en(t0)
    if entrada / camino[0][1] - 1 > bot.MAX_SUBIDA_ESPERA:
        return None
    c0, r0 = bot.COMISION, bot.RED
    try:
        bot.COMISION, bot.RED = c0 * costes.get("comision", 1), r0 * costes.get("red", 1)
        s, kl = f["slippage"] * costes.get("slippage", 1) + costes.get("extra", 0.0), costes.get("liq", 1)
        tokens, coste = bot.comprar_tokens(usd, entrada, liq0 * kl, s), usd + bot.RED

        def vender(parte, t):
            _, precio, liq = en(t)
            return bot.valor_venta(tokens * parte, precio, liq * kl, s)
        p = {"estrategia": estrategia, "entrada": entrada, "maximo": entrada, "ultimo": entrada, "liq": liq0, "liq_entrada": liq0, "hora": t0}
        limite, cobrado, dentro = t0 + f["max_min"] * 60, 0.0, 1.0
        pasos = [x for x in camino if x[0] > t0 + 1e-6]
        pasos = [x for x in pasos if x[0] < limite] + [(limite, *en(limite)[1:])] if camino[-1][0] >= limite else pasos
        for hora, precio, liq in pasos:
            p.update(ultimo=precio, liq=liq, maximo=max(p["maximo"], precio))
            if f.get("mitad") and dentro == 1.0 and precio >= entrada * (1 + f["mitad"]):
                cobrado, dentro = vender(0.5, hora + espera), 0.5
            if bot.motivo_salida(p, hora, f):
                return (cobrado + vender(dentro, hora + espera)) / coste - 1
        return (cobrado + vender(dentro, camino[-1][0])) / coste - 1  # se acabó el recorrido: lo que darían entonces
    finally:
        bot.COMISION, bot.RED = c0, r0


SIN = dict(asegurar_desde=9e9, asegurar=0.0, trailing_desde=9e9, objetivo=None, pozo=None)
SALIDAS = {
    "las de ahora": {},
    "vender al tocar el stop, sin esperar rebote": dict(pozo=None),
    "solo stop y tiempo": SIN,
    "objetivo fijo +20 %": dict(SIN, objetivo=0.20),
    "objetivo fijo +45 %": dict(SIN, objetivo=0.45),
    "vender la mitad a +25 % y dejar el resto": dict(SIN, mitad=0.25, trailing_desde=0.25),
    "recuperar lo puesto a +100 % (vender la mitad)": dict(SIN, mitad=1.0, trailing_desde=1.0),
    "stop móvil desde +15 %": dict(SIN, trailing_desde=0.15),
}


def leer_laboratorio(carpeta):
    ruta = os.path.join(carpeta, "laboratorio.db")
    if not os.path.exists(ruta):
        return []
    db, casos = abrir(ruta), []
    for x in db.execute("SELECT id, hora, estrategia, fuente, simbolo, mint, pool, veto, control, rasgos FROM senales WHERE cerrada=1 ORDER BY hora"):
        s = dict(zip(("id", "hora", "estrategia", "fuente", "simbolo", "mint", "pool", "veto", "control", "rasgos"), x))
        s["rasgos"] = json.loads(s["rasgos"] or "{}")
        s["camino"] = db.execute("SELECT hora, precio, liq FROM precios WHERE senal=? ORDER BY hora", (s["id"],)).fetchall()
        casos.append(s)
    return casos


def apartado_laboratorio(casos):
    print("## 9. Laboratorio: salidas, latencia y filtros sobre precios guardados\n")
    if not casos:
        print("SIN DATOS: el bot no guardaba el recorrido de los precios hasta esta versión. "
              "Se llena solo; este apartado aparece cuando se cierre la primera señal.\n")
        return
    grupos = collections.defaultdict(list)
    for s in casos:
        grupos[s["estrategia"], "control" if s["control"] else "vetada" if s["veto"] else "comprable"].append(s)
    base = lambda s, **k: repetir(s["camino"], bot.BASE_CONTROL.get(s["estrategia"], s["estrategia"]), **k)

    def fila(nombre, v, **k):
        r = [(s["mint"], x) for s in v for x in [base(s, **k)] if x is not None]
        g = collections.defaultdict(list)
        for m, x in r:
            g[m].append(x)
        return (nombre, len(r), pct(st.mean(x for _, x in r)) if r else "—", ic(bootstrap(list(g.values()), 2000)) if r else "—",
                pct(sum(x > 0 for _, x in r) / len(r), False) if r else "—")

    tabla(("Señales", "Casos", "Media neta", "IC 95 %", "Acierto"),
          [fila("%s, %s" % k, v) for k, v in sorted(grupos.items())])
    print("«control» son monedas al azar que pasan los mismos mínimos, sin señal: la señal tiene que batirlas.\n")
    vetos = collections.defaultdict(list)
    for s in casos:
        if s["veto"]:
            vetos[s["veto"].split(":")[0]].append(s)
    if vetos:
        print("### Qué habría pasado con lo vetado\n")
        tabla(("Veto", "Casos", "Media neta", "IC 95 %", "Acierto"), [fila(k, v) for k, v in vetos.items()])
    compra = [s for s in casos if not s["veto"] and not s["control"]]
    if compra:
        print("### Latencia\n")
        tabla(("Retraso en comprar y en vender", "Casos", "Media neta", "IC 95 %", "Acierto"),
              [fila("%s s" % x, compra, retraso=x) for x in (0.5, 2, 5, 10, 30)])
        print("El precio se lee cada 2 s: 0,5 s da lo mismo que 2 s. No se puede medir más fino con estos datos.\n")
        print("### Formas de vender\n")
        tabla(("Salida", "Casos", "Media neta", "IC 95 %", "Acierto"), [fila(k, compra, reglas=v) for k, v in SALIDAS.items()])
        print("### Estrés\n")
        filas = [fila(n, compra, **k) for n, k in ESCENARIOS.items()] + [fila("latencia x3 (6 s)", compra, retraso=6)]
        tabla(("Escenario", "Casos", "Media neta", "IC 95 %", "Acierto"), filas)


# Hipótesis escritas ANTES de tener datos (28-12-2026). No se añaden ni se cambian a mitad: serían otras pruebas.
MINIMO_POR_LADO = 30


def _girada(s):
    r = s["rasgos"]
    v, liq = (r.get("volumen_usd") or {}).get("h1"), r.get("liquidez_usd")
    return v / liq if v and liq else None


def _comprables(casos, estrategia):
    return [s for s in casos if s["estrategia"] == estrategia and not s["veto"]]


HIPOTESIS = {
    "H1": ("Las monedas con carteras gemelas rinden menos: una sola persona puede vender de golpe",
           lambda cs, ia: ([s for s in cs if not s["control"] and not s["veto"]], [s for s in cs if (s["veto"] or "").startswith("carteras gemelas")])),
    "H2": ("Las de creadores con estafas previas rinden menos: repiten el negocio",
           lambda cs, ia: ([s for s in cs if not s["control"] and not s["veto"]], [s for s in cs if "estafas" in (s["veto"] or "")])),
    "H3": ("En tendencia, volumen/liquidez >= 2,3 rinde más: el dinero sigue entrando",
           lambda cs, ia: ([s for s in _comprables(cs, "tendencia") if (_girada(s) or 0) >= 2.3], [s for s in _comprables(cs, "tendencia") if 0 < (_girada(s) or 0) < 2.3])),
    "H4": ("Paciente bate a comprar al azar a los 5 minutos: aguantar 5 minutos creciendo filtra las muertas",
           lambda cs, ia: (_comprables(cs, "paciente"), _comprables(cs, "control 5min"))),
    "H5": ("La señal de tendencia bate a comprar al azar entre las aptas",
           lambda cs, ia: (_comprables(cs, "tendencia"), _comprables(cs, "control tendencia"))),
    "H6": ("Lo que la IA aprueba rinde más que lo que rechaza",
           lambda cs, ia: ([x for x in ia if x["decision"] != "no"], [x for x in ia if x["decision"] == "no"])),
    "H7": ("En Paciente, objetivo +20 % rinde más que el actual: estas monedas se hunden de golpe", ("paciente", dict(objetivo=0.20))),
    "H8": ("En Paciente, vender la mitad a +25 % y dejar correr el resto rinde más que el actual", ("paciente", SALIDAS["vender la mitad a +25 % y dejar el resto"])),
    "H9": ("Las señales de los 90 segundos baten a comprar al azar a los 90 segundos",
           lambda cs, ia: (_comprables(cs, "nuevas") + _comprables(cs, "amplio"), _comprables(cs, "control 90s"))),
}


def rendimiento(s):
    return s["resultado"] if "resultado" in s else repetir(s["camino"], bot.BASE_CONTROL.get(s["estrategia"], s["estrategia"]))


def contrastar(a, b, n=2000):
    """(diferencia de medias, p de una cola) remuestreando monedas enteras. a y b: {moneda: [resultados]}."""
    media = lambda g: st.mean(x for v in g for x in v)
    a, b, azar = list(a.values()), list(b.values()), random.Random(SEMILLA)
    d = media(a) - media(b)
    return d, sum(media(azar.choices(a, k=len(a))) - media(azar.choices(b, k=len(b))) <= 0 for _ in range(n)) / n


def probar(clave, casos, ia):
    """(n de a, n de b, diferencia, p) o (n, n, None, None) si faltan casos."""
    que = HIPOTESIS[clave][1]
    a, b = collections.defaultdict(list), collections.defaultdict(list)
    if isinstance(que, tuple):  # misma moneda con dos formas de vender: se mide la diferencia de cada una
        estrategia, reglas = que
        for s in _comprables(casos, estrategia):
            x, y = repetir(s["camino"], estrategia, reglas=reglas), repetir(s["camino"], estrategia)
            if x is not None and y is not None:
                a[s["mint"]].append(x - y)
        b["cero"] = [0.0]
    else:
        for grupo, destino in zip(que(casos, ia), (a, b)):
            for s in grupo:
                x = rendimiento(s)
                if x is not None:
                    destino[s["mint"]].append(x)
    na, nb = (sum(map(len, g.values())) for g in (a, b))
    if na < MINIMO_POR_LADO or (nb < MINIMO_POR_LADO and not isinstance(que, tuple)):
        return na, nb, None, None
    return (na, nb, *contrastar(a, b))


def partir(xs, desde, hasta):
    """Trozo por tiempo, nunca al azar: así nada del futuro se cuela en el pasado."""
    xs = sorted(xs, key=lambda x: x["hora"])
    return xs[int(len(xs) * desde):int(len(xs) * hasta)]


def apartado_hipotesis(casos, ia):
    print("## 10. Hipótesis escritas de antemano\n")
    trozo = lambda a, b: (partir(casos, a, b), partir(ia, a, b))
    dev, val = {k: probar(k, *trozo(0, .6)) for k in HIPOTESIS}, {k: probar(k, *trozo(.6, .8)) for k in HIPOTESIS}
    con = sorted((r[3], k) for k, r in dev.items() if r[3] is not None)
    holm, peor = {}, 0.0
    for i, (p, k) in enumerate(con):  # corrección de Holm: probar nueve cosas exige más a cada una
        peor = max(peor, min(1.0, p * (len(HIPOTESIS) - i)))
        holm[k] = peor
    filas = []
    for k, (texto, _) in HIPOTESIS.items():
        a, b, d, p = dev[k]
        va, vb, vd, vp = val[k]
        pasa = d is not None and holm[k] < 0.05 and vd is not None and vd > 0
        filas.append((k, texto, "%d / %d" % (a, b), "—" if d is None else "%s (p %.3f)" % (pct(d), holm[k]), "%d / %d" % (va, vb),
                      "—" if vd is None else pct(vd), "FALTAN DATOS" if d is None or vd is None else "lista para la prueba final" if pasa else "no se sostiene"))
    tabla(("", "Hipótesis", "Casos en desarrollo", "Diferencia (p corregida)", "Casos en validación", "Diferencia", "Estado"), filas)
    print("Primer 60 %% del tiempo para desarrollo, 20 %% para validación. El último 20 %% está cerrado: se abre una vez con "
          "«--prueba-final». Hacen falta %d casos por lado en cada trozo. p con corrección de Holm por %d pruebas.\n" % (MINIMO_POR_LADO, len(HIPOTESIS)))


def prueba_final(carpeta, clave, casos, ia):
    ruta = os.path.join(carpeta, "pruebas-finales.json")
    try:
        with open(ruta, encoding="utf-8") as f:
            hechas = json.load(f)
    except FileNotFoundError:
        hechas = {}
    if clave not in HIPOTESIS:
        print("No existe la hipótesis %s. Hay: %s" % (clave, ", ".join(HIPOTESIS)))
        return 2
    if clave in hechas:
        print("La prueba final de %s ya se usó el %s: %s" % (clave, hechas[clave]["dia"], hechas[clave]["resultado"]))
        return 1
    a, b, d, p = probar(clave, partir(casos, .8, 1), partir(ia, .8, 1))
    if d is None:
        print("%s: FALTAN DATOS (%d / %d casos, hacen falta %d por lado). La prueba final no se ha gastado." % (clave, a, b, MINIMO_POR_LADO))
        return 1
    r = "diferencia %s, p %.3f, %d / %d casos: %s" % (pct(d), p, a, b, "SE CONFIRMA" if d > 0 and p < 0.05 else "NO SE CONFIRMA")
    hechas[clave] = {"dia": time.strftime("%d/%m/%Y %H:%M"), "resultado": r}
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(hechas, f, ensure_ascii=False, indent=1)
    print("%s: %s" % (clave, r))
    return 0


def veredicto(ops, carteras, casos):
    print("## 11. Veredicto\n")
    actuales = [o for o in ops if o.get("modelo") == bot.MODELO]
    dias = (max(o["salida"] for o in actuales) - min(o["entrada"] for o in actuales)) / 86400 if actuales else 0.0
    m = metricas(actuales) if actuales else None
    doble = [x for x in (recalcular(o, **ESCENARIOS["costes x2"]) for o in actuales) if x is not None]
    sin3 = sorted((o["ret"] for o in actuales), reverse=True)[3:]
    vivas = [c for c in carteras if c["nombre"] in ("bot_papel.db", "ia/bot_papel.db")] or carteras
    caida = max([caida_maxima([v["cartera"] for _, v in c["saldos"]] or [1]) for c in vivas], default=0.0)
    pruebas = [
        ("Operaciones con el modelo actual", len(actuales), ">= %d" % CRITERIOS["operaciones"], len(actuales) >= CRITERIOS["operaciones"]),
        ("Días", "%.1f" % dias, ">= %d" % CRITERIOS["dias"], dias >= CRITERIOS["dias"]),
        ("Límite inferior del IC 95 %", pct(m["ic"][0]) if m and m["ic"] else "—", "> 0", bool(m and m["ic"] and m["ic"][0] > 0)),
        ("Profit factor", "%.2f" % m["pf"] if m else "—", "> 1,3", bool(m and m["pf"] > CRITERIOS["profit_factor"])),
        ("Media sin las 3 mejores", pct(st.mean(sin3)) if sin3 else "—", "> 0", bool(sin3 and st.mean(sin3) > 0)),
        ("Media con costes x2", pct(st.mean(doble)) if doble else "—", "> 0", bool(doble and st.mean(doble) > 0)),
        ("Peor caída", pct(caida, False), "< 15 %", caida < CRITERIOS["caida"])]
    tabla(("Criterio", "Ahora", "Hace falta", "¿Cumple?"), [(a, b, c, "SÍ" if d else "NO") for a, b, c, d in pruebas])
    todo = metricas(ops) if ops else None
    if all(x[3] for x in pruebas):
        v = "VENTAJA PROBADA EN PAPEL"
    elif len(actuales) >= CRITERIOS["operaciones"]:
        v = "SIN VENTAJA" if m["media"] <= 0 else "PROMETEDOR, FALTAN DATOS"
    elif todo and todo["ic"] and todo["ic"][1] < 0:
        v = "SIN VENTAJA hasta ahora: con todas las ventas guardadas, también las de reglas ya apagadas, hasta el límite alto del intervalo es negativo"
    else:
        v = "FALTAN DATOS: %d de %d operaciones y %.0f de %d días" % (len(actuales), CRITERIOS["operaciones"], dias, CRITERIOS["dias"])
    print("**%s**\n" % v)


def generar(carpeta):
    carteras = leer(carpeta)
    ops = sorted((o for c in carteras for o in c["ops"]), key=lambda o: o["salida"])
    casos = leer_laboratorio(carpeta)
    print("# Informe de Criptovigía: bot de memecoins en papel\n")
    if not ops and not casos:
        print("Aún no hay operaciones cerradas en %s." % carpeta)
        return 1
    if ops:
        print("Datos: %d ventas de %d carteras, del %s al %s. Simulado: nada de esto es dinero real.\n" % (
            len(ops), len(carteras), *(time.strftime("%d/%m/%Y %H:%M", time.localtime(t)) for t in (ops[0]["entrada"], ops[-1]["salida"]))))
        apartado_carteras(carteras)
        apartado_metricas(ops)
        apartado_referencias(carteras, ops)
        apartado_desglose(ops)
        apartado_estres(ops)
        apartado_objetivos(ops)
        apartado_riesgo(ops)
        apartado_filtros(carteras)
        apartado_ia(carteras)
    apartado_laboratorio(casos)
    apartado_hipotesis(casos, [x for c in carteras if c["con_ia"] for x in c["ia"]])
    veredicto(ops, carteras, casos)
    return 0


def main(args):
    carpeta, salida, final = AQUI, None, None
    while args:
        a = args.pop(0)
        if a in ("--datos", "--salida", "--prueba-final") and args:
            if a == "--datos":
                carpeta = args.pop(0)
            elif a == "--prueba-final":
                final = args.pop(0).upper()
            else:
                salida = args.pop(0)
        else:
            print(__doc__)
            return 2
    if final:
        return prueba_final(carpeta, final, leer_laboratorio(carpeta), [x for c in leer(carpeta) if c["con_ia"] for x in c["ia"]])
    texto = io.StringIO()
    with contextlib.redirect_stdout(texto):
        r = generar(carpeta)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print(texto.getvalue())
    if salida:
        with open(salida, "w", encoding="utf-8") as f:
            f.write(texto.getvalue())
    return r


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
