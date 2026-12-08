#!/usr/bin/env python3
import argparse
import re
import shutil
import socket
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

LOG_PATH = Path.home() / ".claude-projects-hub" / "limpieza.log"
VHDX = Path.home() / "AppData" / "Local" / "Docker" / "wsl" / "disk" / "docker_data.vhdx"
DOCKER = shutil.which("docker") or r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"
MYSQL = shutil.which("mysql") or str(next(Path(r"C:\laragon\bin\mysql").glob("*/bin/mysql.exe"), "mysql"))
MYSQL_HOST, MYSQL_PORT = "127.0.0.1", 3306
PROTEGIDAS = {"warren_test", "mysql", "sys", "information_schema", "performance_schema"}
NOMBRE_SEGURO = re.compile(r"^\w+$", re.ASCII)
REPLICA_CI = re.compile(r"^\w+_ci_\w+$", re.ASCII)
VOLUMEN_ANONIMO = re.compile(r"^[0-9a-f]{64}$")
HORAS_MIN_REPLICA = 6
GB = 1024 ** 3
UNIDADES = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}
REINTENTAR = ("apagado", "error")
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
SQL_BASES = ("SELECT s.schema_name, COALESCE(MAX(t.create_time), '') "
             "FROM information_schema.schemata s "
             "LEFT JOIN information_schema.tables t ON t.table_schema = s.schema_name "
             "GROUP BY s.schema_name")
COMPACTAR = ('wsl --shutdown; "select vdisk file=`"$env:LOCALAPPDATA\\Docker\\wsl\\disk\\'
             'docker_data.vhdx`"","attach vdisk readonly","compact vdisk","detach vdisk" | '
             'Set-Content $env:TEMP\\compactar-docker.txt; diskpart /s $env:TEMP\\compactar-docker.txt')


def correr(cmd, timeout=300):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, "", str(exc)


def ultima_linea(texto):
    return (texto.splitlines() or ["sin detalle"])[-1]


def a_bytes(texto):
    m = re.fullmatch(r"([\d.]+)\s*([kKMGT]?B)", texto.strip())
    return int(float(m.group(1)) * UNIDADES[m.group(2).upper()]) if m else 0


def legible(n):
    for unidad, factor in (("GB", GB), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= factor:
            return f"{n / factor:.1f} {unidad}".replace(".", ",")
    return f"{n} B"


def liberado_en(salida):
    return sum(a_bytes(t) for t in re.findall(r"^Total(?: reclaimed space)?:\s*(\S+)", salida, re.M))


def volumenes_anonimos(nombres):
    return [v for v in nombres if VOLUMEN_ANONIMO.match(v)]


def replicas_a_borrar(bases, ahora, extra=()):
    limite = ahora - timedelta(hours=HORAS_MIN_REPLICA)
    return sorted(n for n, creada in bases.items()
                  if n not in PROTEGIDAS and NOMBRE_SEGURO.match(n)
                  and (n in extra or (REPLICA_CI.match(n) and creada and creada < limite)))


def podar_docker():
    _, lista, _ = correr([DOCKER, "ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}"])
    nombres = dict(linea.split(" ", 1) for linea in lista.splitlines() if " " in linea)
    borrados, liberado, errores = [], 0, []
    for args in (["container", "prune", "-f", "--filter", "until=24h"],
                 ["image", "prune", "-f"], ["builder", "prune", "-f"]):
        rc, salida, err = correr([DOCKER, *args])
        if rc != 0:
            errores.append(f"{args[0]} prune: {ultima_linea(err)}")
        borrados += [nombres[t] for t in salida.split() if t in nombres]
        liberado += liberado_en(salida)
    return borrados, liberado, errores


def resumen(componente, partes, errores):
    detalle = "; ".join(partes + errores) or "nada que limpiar"
    return ("error" if errores else "done"), f"{componente}: {detalle}."


def volumenes(cfg):
    _, vols, _ = correr([DOCKER, "volume", "ls", "-q", "--filter", "dangling=true"])
    anonimos = volumenes_anonimos(vols.split())
    if not anonimos:
        return []
    if not cfg["limpieza_volumenes_anonimos"]:
        return [f"{len(anonimos)} volumen(es) anónimo(s) sin uso que no se borran "
                f"({', '.join(v[:12] for v in anonimos)})"]
    rc, _, err = correr([DOCKER, "volume", "rm", *anonimos])
    return [f"borró {len(anonimos)} volumen(es) anónimo(s) sin uso" if rc == 0
            else f"volúmenes: {ultima_linea(err)}"]


def limpiar_docker(cfg):
    if correr([DOCKER, "info", "--format", "{{.ServerVersion}}"], 60)[0] != 0:
        return "apagado", "Docker: apagado, no se limpió."
    borrados, liberado, errores = podar_docker()
    partes = [f"borró {len(borrados)} contenedor(es) detenido(s) ({', '.join(borrados)})"] if borrados else []
    if liberado:
        partes.append(f"liberó {legible(liberado)} dentro del disco virtual")
    return resumen("Docker", partes + volumenes(cfg), errores)


def mysql_arriba():
    try:
        socket.create_connection((MYSQL_HOST, MYSQL_PORT), timeout=2).close()
        return True
    except OSError:
        return False


def mysql(sql):
    return correr([MYSQL, "--protocol=TCP", "-h", MYSQL_HOST, "-P", str(MYSQL_PORT), "-u", "root",
                   "-N", "-B", "-r", "-e", sql], 600)


def leer_bases():
    rc, salida, err = mysql(SQL_BASES)
    if rc != 0:
        raise OSError(ultima_linea(err))
    filas = [linea.split("\t") for linea in salida.splitlines()]
    return {f[0]: datetime.fromisoformat(f[1]) if f[1] else None for f in filas if len(f) == 2}


def peso_carpeta(carpeta):
    try:
        return sum(f.stat().st_size for f in Path(carpeta).rglob("*") if f.is_file())
    except OSError:
        return 0


def borrar_replicas(bases, extra):
    datadir = mysql("SELECT @@datadir")[1]
    borradas, liberado, errores = [], 0, []
    for nombre in replicas_a_borrar(bases, datetime.now(), extra):
        peso = peso_carpeta(Path(datadir) / nombre) if datadir else 0
        rc, _, err = mysql(f"DROP DATABASE `{nombre}`")
        if rc == 0:
            borradas.append(f"{nombre} ({legible(peso)})")
            liberado += peso
        else:
            errores.append(f"{nombre}: {ultima_linea(err)}")
    return ([f"borró {', '.join(borradas)}; liberó {legible(liberado)}"] if borradas else []), errores


def peso_binlogs():
    rc, salida, _ = mysql("SHOW BINARY LOGS")
    return sum(int(f.split("\t")[1]) for f in salida.splitlines()) if rc == 0 else None


def purgar_binlogs(dias):
    antes = peso_binlogs() if dias else None
    if antes is None:
        return [], []
    rc, _, err = mysql(f"PURGE BINARY LOGS BEFORE NOW() - INTERVAL {int(dias)} DAY")
    if rc != 0:
        return [], [f"binlogs: {ultima_linea(err)}"]
    liberado = antes - (peso_binlogs() or 0)
    return ([f"purgó binlogs de más de {int(dias)} días; liberó {legible(liberado)}"]
            if liberado > 0 else []), []


def limpiar_mysql(cfg):
    if not mysql_arriba():
        return "apagado", "MySQL: apagado, no se limpió."
    try:
        bases = leer_bases()
    except OSError as exc:
        return "error", f"MySQL: no pude leer las bases ({exc})."
    partes, errores = borrar_replicas(bases, cfg.get("limpieza_borrar", ()))
    binlogs, err_binlogs = purgar_binlogs(cfg.get("limpieza_binlogs_dias", 0))
    return resumen("MySQL", partes + binlogs, errores + err_binlogs)


def revisar_disco(cfg):
    vhdx = VHDX.stat().st_size if VHDX.exists() else 0
    libre = shutil.disk_usage(Path.home().anchor).free
    texto = f"Disco: docker_data.vhdx {legible(vhdx)}, C: libre {legible(libre)}."
    tope, minimo = cfg["limpieza_vhdx_max_gb"], cfg["limpieza_c_min_libre_gb"]
    avisos = [aviso for aviso, pasa in ((f"el vhdx pasa los {tope} GB", vhdx > tope * GB),
                                        (f"C: tiene menos de {minimo} GB libres", libre < minimo * GB))
              if pasa]
    if not avisos:
        return "done", texto
    return "aviso", (f"{texto} AVISO: {' y '.join(avisos)}. Para compactar el vhdx, con Docker "
                     f"Desktop cerrado y en PowerShell como administrador: {COMPACTAR}")


COMPONENTES = (("docker", limpiar_docker), ("mysql", limpiar_mysql), ("disco", revisar_disco))


def escribir_log(texto):
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {texto}\n")


def registrar(conn, tipo, dia, estado, texto, limite):
    ahora = datetime.now().isoformat()
    conn.execute(
        "INSERT INTO auto_runs(item_type, item_id, project, status, attempts, result, created_at, "
        "finished_at) VALUES (?, ?, '*', ?, 1, ?, ?, ?) ON CONFLICT(item_type, item_id) DO UPDATE "
        "SET status=excluded.status, result=excluded.result, attempts=attempts+1, "
        "finished_at=excluded.finished_at", (tipo, dia, estado, texto[:limite], ahora, ahora))
    conn.commit()


def diaria(conn, cfg, hoy=None, forzar=False):
    dia = int(f"{(hoy or datetime.now()):%Y%m%d}")
    hechas = []
    for nombre, revisar in COMPONENTES:
        tipo = f"limpieza-{nombre}"
        fila = conn.execute("SELECT status FROM auto_runs WHERE item_type=? AND item_id=?",
                            (tipo, dia)).fetchone()
        if fila and fila[0] not in REINTENTAR and not forzar:
            continue
        estado, texto = revisar(cfg)
        if fila and fila[0] == estado and estado in REINTENTAR and not forzar:
            continue
        escribir_log(texto)
        registrar(conn, tipo, dia, estado, texto, cfg.get("result_max_chars", 2000))
        hechas.append(texto)
    return hechas


def main():
    ap = argparse.ArgumentParser(description="Limpieza de Docker y de las bases de prueba locales.")
    ap.add_argument("--borrar", nargs="*", default=[],
                    help="bases locales a borrar ahora, aunque no sean réplicas del CI "
                         "(las protegidas nunca)")
    args = ap.parse_args()
    import nexus_listener as nl
    conn = nl.db()
    try:
        for texto in diaria(conn, {**nl.load_config(), "limpieza_borrar": args.borrar}, forzar=True):
            print(texto)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
