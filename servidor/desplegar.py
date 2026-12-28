#!/usr/bin/python3
"""Pone una versión del bot en esta máquina. Lo ejecuta root: bot-desplegar COMMIT | ultima

Baja el código de S3, pasa las pruebas, lo cambia y comprueba que funciona. Si algo va mal, vuelve a la versión
que había. En una máquina nueva recupera antes la última copia de las carteras.
"""
import fcntl
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

import boto3
from botocore.exceptions import ClientError

CASA = os.environ.get("BOT_CASA", "/opt/criptovigia")
UNIDADES = os.environ.get("BOT_UNIDADES", "/etc/systemd/system")
ORDENES = os.environ.get("BOT_ORDENES", "/usr/local/bin")
BUENA = os.environ.get("BOT_BUENA", "/var/lib/bot-desplegar")  # servicios de la última versión buena; el bot no puede tocarla
CONF = os.environ.get("BOT_CONF", "/etc/criptovigia.env")
SERVICIOS = ["criptovigia.service", "bot-web.service"]
TIEMPOS = ["bot-metricas.timer", "bot-copia.timer"]
# Esto no viene en el código: son las carteras y las claves de esta máquina
SUYO = re.compile(r"^(acceso|ia|con-ia|logs|VERSION|.*\.(db|db-wal|db-shm|lock|log|log\.1|freno|parar|arrancar))$")


def decir(x):
    print(time.strftime("%H:%M:%S"), x, flush=True)


def orden(*x, **k):
    return subprocess.run(x, check=k.pop("check", True), **k)


def como_bot(*x, **k):
    return orden("runuser", "-u", "bot", "--", "env", "HOME=" + CASA, *x, **k)


def bajar(s3, bucket, version, donde):
    ruta = os.path.join(donde, "version.tar.gz")
    s3.download_file(bucket, "versiones/%s.tar.gz" % version, ruta)
    with tarfile.open(ruta) as t:
        t.extractall(donde, filter="data")  # no deja salir de la carpeta ni crear dispositivos


def probar(codigo):
    for x in ("pruebas.py", "pruebas_web.py"):
        r = como_bot("/usr/bin/python3", os.path.join(codigo, x), check=False, capture_output=True, text=True, cwd=codigo)
        if r.returncode:
            raise RuntimeError("no pasa %s:\n%s" % (x, r.stderr[-1500:]))
        decir("%s: bien" % x)


def quitar_codigo():
    for x in os.listdir(CASA):
        ruta = os.path.join(CASA, x)
        if SUYO.search(x):
            continue
        if os.path.isdir(ruta):
            shutil.rmtree(ruta)
        else:
            os.remove(ruta)


def poner(codigo):
    quitar_codigo()
    for x in os.listdir(codigo):
        if SUYO.search(x):
            continue
        origen, destino = os.path.join(codigo, x), os.path.join(CASA, x)
        shutil.copytree(origen, destino) if os.path.isdir(origen) else shutil.copy2(origen, destino)
    orden("chown", "-R", "bot:bot", CASA)
    orden("chmod", "-R", "u=rwX,go=", CASA)


def guardar_codigo(donde):
    for x in os.listdir(CASA):
        ruta = os.path.join(CASA, x)
        if SUYO.search(x):
            continue
        if os.path.isdir(ruta):
            shutil.copytree(ruta, os.path.join(donde, x))
        else:
            shutil.copy2(ruta, donde)


def poner_unidades(origen):
    for x in os.listdir(origen):
        if x.endswith((".service", ".timer", ".path")):
            orden("install", "-m", "644", os.path.join(origen, x), UNIDADES)
    orden("install", "-m", "755", os.path.join(origen, "bot-web"), ORDENES)
    orden("systemctl", "daemon-reload")


def servicios(que):
    orden("systemctl", que, *SERVICIOS, *TIEMPOS, check=que != "stop")


def funciona(desde, espera=120):
    """El servicio sigue en pie y ha leído precios después de arrancarlo: una lectura de la versión anterior no cuenta."""
    hasta = time.time() + espera
    while time.time() < hasta:
        time.sleep(3)
        r = como_bot("/usr/bin/python3", os.path.join(CASA, "vigia.py"), "retraso", check=False, capture_output=True, text=True, cwd=CASA)
        vivo = orden("systemctl", "is-active", "--quiet", SERVICIOS[0], check=False).returncode == 0
        if vivo and r.returncode == 0 and float(r.stdout) < time.time() - desde:
            return True
    return False


def main(version):
    if not re.fullmatch(r"[0-9a-f]{40}|ultima", version):
        decir("versión no válida")
        return 2
    with open(CONF) as f:
        conf = dict(x.strip().split("=", 1) for x in f if "=" in x)
    s3 = boto3.client("s3", region_name=conf["AWS_DEFAULT_REGION"])
    if version == "ultima":
        try:
            version = s3.get_object(Bucket=conf["BUCKET"], Key="versiones/ultima")["Body"].read(40).decode()
        except ClientError as e:
            decir("no hay ninguna versión desplegada (%s)" % e.response["Error"]["Code"])
            return 1
        if not re.fullmatch(r"[0-9a-f]{40}", version):
            decir("versiones/ultima no es un commit")
            return 2
    with tempfile.TemporaryDirectory(prefix="bot-") as d:
        os.chmod(d, 0o755)
        nuevo, viejo = os.path.join(d, "nuevo"), os.path.join(d, "viejo")
        os.mkdir(nuevo)
        decir("bajo la versión %s" % version[:7])
        bajar(s3, conf["BUCKET"], version, nuevo)
        codigo, sistema = os.path.join(nuevo, "bot"), os.path.join(nuevo, "servidor")
        shutil.copy2(os.path.join(sistema, "vigia.py"), codigo)
        orden("chown", "-R", "bot:bot", codigo)  # «sistema» sigue siendo de root: de ahí salen los servicios
        probar(codigo)

        estrena = not os.path.exists(os.path.join(CASA, "bot_papel.py"))
        if not estrena:
            os.mkdir(viejo)
            guardar_codigo(viejo)
            servicios("stop")
        poner(codigo)
        poner_unidades(sistema)
        if estrena:
            como_bot("/usr/bin/env", "BUCKET=" + conf["BUCKET"], "AWS_DEFAULT_REGION=" + conf["AWS_DEFAULT_REGION"],
                     "/usr/bin/python3", os.path.join(CASA, "vigia.py"), "restaurar", cwd=CASA)
        desde = time.time()
        orden("systemctl", "enable", "--now", *SERVICIOS, *TIEMPOS, "criptovigia.path")
        if funciona(desde):
            shutil.rmtree(BUENA, ignore_errors=True)
            shutil.copytree(sistema, BUENA)
            with open(os.path.join(CASA, "VERSION"), "w") as f:
                f.write(version + "\n")
            decir("versión %s funcionando" % version[:7])
            return 0
        decir("la versión %s no arranca bien" % version[:7])
        servicios("stop")
        if estrena:
            return 1
        poner(viejo)
        poner_unidades(BUENA)
        desde = time.time()
        servicios("start")
        decir("he vuelto a la versión anterior: %s" % ("funciona" if funciona(desde) else "TAMPOCO funciona, mírala a mano"))
        return 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    with open("/run/bot-desplegar.lock", "w") as cerrojo:
        fcntl.flock(cerrojo, fcntl.LOCK_EX)  # de uno en uno
        try:
            sys.exit(main(sys.argv[1]))
        except (RuntimeError, OSError, ClientError, subprocess.CalledProcessError, tarfile.TarError) as e:
            decir("despliegue cancelado: %s" % e)
            sys.exit(1)
