#!/usr/bin/python3
"""Vigila el bot desde la propia máquina: vigia.py retraso | metricas | copiar | restaurar

  retraso     segundos desde la última vez que el bot leyó precios
  metricas    manda eso y los saldos a CloudWatch (cada minuto)
  copiar      guarda las carteras en S3 (cada hora)
  restaurar   si aquí no hay carteras, trae la última copia
"""
import os
import sqlite3
import sys
import tarfile
import tempfile
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import bot_papel as bot  # noqa: E402
from datos import Datos  # noqa: E402

CARTERAS = ("bot_papel.db", "laboratorio.db")  # sin la carpeta acceso: lleva claves y no sale de la máquina


def leer():
    d = Datos(AQUI)
    d._leer_db()
    return d.estado


def retraso():
    e = leer()
    return time.time() - max(e["ultima"].values()) if e and e["ultima"] else None


def metricas():
    import boto3
    e, s = leer(), retraso()
    datos = [{"MetricName": "SegundosSinLeer", "Value": min(s, 86400) if s is not None else 86400, "Unit": "Seconds"}]
    if e:
        datos.append({"MetricName": "Saldo", "Value": round(bot.saldo(e["cartera"]), 2), "Unit": "None"})
    boto3.client("cloudwatch").put_metric_data(Namespace=os.environ["ESPACIO"], MetricData=datos)


def copiar():
    import boto3
    with tempfile.TemporaryDirectory() as d:
        paquete = os.path.join(d, "copia.tar.gz")
        with tarfile.open(paquete, "w:gz") as t:
            for x in CARTERAS:
                if os.path.exists(os.path.join(AQUI, x)):
                    a, b = sqlite3.connect(os.path.join(AQUI, x)), sqlite3.connect(os.path.join(d, x))
                    a.backup(b)  # coherente aunque el bot esté escribiendo
                    a.close()
                    b.close()
                    t.add(os.path.join(d, x), x)
        s3 = boto3.client("s3")
        for clave in ("copias/%s.tar.gz" % time.strftime("%Y-%m-%d-%H%M"), "copias/ultima.tar.gz"):
            s3.upload_file(paquete, os.environ["BUCKET"], clave)
    print("copia guardada")


def restaurar():
    import boto3
    from botocore.exceptions import ClientError
    if os.path.exists(os.path.join(AQUI, CARTERAS[0])):
        print("aquí ya hay carteras: no toco nada")
        return
    with tempfile.TemporaryDirectory() as d:
        paquete = os.path.join(d, "copia.tar.gz")
        try:
            boto3.client("s3").download_file(os.environ["BUCKET"], "copias/ultima.tar.gz", paquete)
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey"):
                print("no hay copias: el bot empieza con una cartera nueva")
                return
            raise
        with tarfile.open(paquete) as t:
            t.extractall(d, filter="data")
        for x in CARTERAS:
            if os.path.exists(os.path.join(d, x)):
                db = sqlite3.connect(os.path.join(d, x))
                sana = db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                db.close()
                if not sana:
                    raise SystemExit("la copia de %s está dañada: no la uso" % x)
        for x in CARTERAS:
            if os.path.exists(os.path.join(d, x)):
                a, b = sqlite3.connect(os.path.join(d, x)), sqlite3.connect(os.path.join(AQUI, x))
                a.backup(b)
                a.close()
                b.close()
    print("carteras recuperadas de la última copia")


if __name__ == "__main__":
    que = sys.argv[1] if len(sys.argv) == 2 else ""
    if que == "retraso":
        r = retraso()
        if r is None:
            sys.exit("aún no hay lecturas")
        print("%.1f" % r)
    elif que in ("metricas", "copiar", "restaurar"):
        {"metricas": metricas, "copiar": copiar, "restaurar": restaurar}[que]()
    else:
        sys.exit(__doc__)
