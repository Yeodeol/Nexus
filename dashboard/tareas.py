#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import html
import json
import sqlite3
from datetime import datetime

ESTADOS = (("entrada", "Entrada"), ("desarrollo", "Desarrollo"),
           ("pendiente_negocio", "Pendiente negocio"),
           ("bloqueado_dependencia", "Bloqueado por dependencia"), ("qa", "QA"), ("uat", "UAT"),
           ("documentar", "Documentar"), ("listo_prod", "Listo para prod"), ("cerrado", "Cerrado"))
ORDEN = {k: i for i, (k, _) in enumerate(ESTADOS)}
ETIQUETA = dict(ESTADOS)
SESION = {"trabajando": "trabajando", "esperando_te": "te espera", "en_pausa": "en pausa",
          "abierta": "abierta", "sin_senal": "sin señal"}
SIN_SENAL_HORAS = 12


def esc(s):
    return html.escape(str(s if s is not None else ""))


def _ts(iso):
    try:
        return datetime.fromisoformat(iso or "")
    except ValueError:
        return None


def hace(iso, now):
    t = _ts(iso)
    if t is None:
        return ""
    m = int((now - t).total_seconds() // 60)
    if m < 1:
        return "recién"
    if m < 60:
        return f"hace {m} min"
    if m < 1440:
        return f"hace {m // 60} h"
    return f"hace {m // 1440} d"


def _estado_sesion(s, now):
    t = _ts(s["last_seen"])
    viejo = t is None or (now - t).total_seconds() > SIN_SENAL_HORAS * 3600
    return "sin_senal" if viejo and s["state"] in ("trabajando", "abierta") else s["state"]


def _sprint_jira(t):
    return (json.loads(t.get("checks") or "{}").get("jira") or {}).get("sprint")


def calendario(tasks, now):
    hoy = now.isoformat()
    vistos = {s["id"]: s for s in map(_sprint_jira, tasks) if s and "" < s["inicio"] <= hoy}
    return sorted(vistos.values(), key=lambda s: s["inicio"])


def _id(sprint):
    return (sprint or {}).get("id")


def _sprint_de(t, cal):
    sprint = _sprint_jira(t)
    if sprint or t["status"] != "cerrado":
        return sprint
    previos = [s for s in cal if s["inicio"] <= (t["updated_at"] or "")]
    return previos[-1] if previos else None


def _para_despues(t, sprint):
    return t["status"] == "entrada" and (sprint or {}).get("estado") == "future"


def filtro_sprint(t, cal):
    sprint = _sprint_de(t, cal)
    marcas = {str(sprint["id"])} if sprint else set()
    abierta = t["status"] != "cerrado" and not _para_despues(t, sprint)
    if abierta or _id(sprint) == _id(cal[-1] if cal else None):
        marcas.add("actual")
    return " ".join(sorted(marcas))


def collect(con, now=None):
    now = now or datetime.now()
    try:
        tasks = [dict(r) for r in con.execute("SELECT * FROM tasks")]
        sessions = [dict(r) for r in con.execute(
            "SELECT * FROM task_sessions WHERE state<>'cerrada' ORDER BY last_seen DESC")]
    except sqlite3.OperationalError:
        return {"tareas": [], "cerradas": [], "sin_tarea": [], "te_necesitan": [],
                "por_estado": {}, "sprints": []}
    try:
        partes = [dict(r) for r in con.execute("SELECT * FROM task_parts ORDER BY project")]
    except sqlite3.OperationalError:
        partes = []
    partes_por_ref = {}
    for p in partes:
        partes_por_ref.setdefault(p["ref"], []).append(p)
    por_ref = {}
    for s in sessions:
        s["vista"] = _estado_sesion(s, now)
        por_ref.setdefault(s["ref"], []).append(s)
    por_estado = {}
    tareas, cerradas, te_necesitan = [], [], []
    sprints = calendario(tasks, now)
    for t in tasks:
        por_estado[t["status"]] = por_estado.get(t["status"], 0) + 1
        t["sprint"] = filtro_sprint(t, sprints)
        t["sesiones"] = por_ref.get(t["ref"], [])
        t["partes"] = partes_por_ref.get(t["ref"], [])
        t["proyectos"] = sorted({t["project"]} | {x["project"] for x in t["sesiones"] + t["partes"]}
                                - {""})
        t["actividad"] = max([t["updated_at"] or ""] + [s["last_seen"] or "" for s in t["sesiones"]])
        if t["status"] == "cerrado":
            cerradas.append(t)
            continue
        tareas.append(t)
        esperando = [s for s in t["sesiones"] if s["state"] == "esperando_te"]
        if t["needs_user"] or esperando:
            te_necesitan.append({"ref": t["ref"], "proyectos": t["proyectos"],
                                 "que": t["needs_user"] or esperando[0]["detail"]
                                 or "sesión esperando tu respuesta",
                                 "desde": esperando[0]["last_seen"] if esperando
                                 else t["updated_at"]})
    sin_tarea = por_ref.get("", [])
    te_necesitan += [{"ref": "", "proyectos": [s["project"]], "desde": s["last_seen"],
                      "que": s["detail"] or "sesión esperando tu respuesta"}
                     for s in sin_tarea if s["state"] == "esperando_te"]
    tareas.sort(key=lambda t: t["actividad"], reverse=True)
    tareas.sort(key=lambda t: ORDEN.get(t["status"], 99))
    cerradas.sort(key=lambda t: t["actividad"], reverse=True)
    return {"tareas": tareas, "cerradas": cerradas, "sin_tarea": sin_tarea[:30],
            "te_necesitan": te_necesitan, "por_estado": por_estado, "sprints": sprints}


def opciones_sprint(data):
    cal = data["sprints"]
    actual = f"{esc(cal[-1]['nombre'])} (actual)" if cal else "sprint actual"
    anteriores = "".join(f"<option value='{esc(s['id'])}'>{esc(s['nombre'])}</option>"
                         for s in reversed(cal[:-1]))
    return (f"<option value='actual'>{actual}</option>{anteriores}"
            "<option value='todos'>todos los sprints</option>")


def _marcas_html(t):
    c = json.loads(t.get("checks") or "{}")
    cal = c.get("calidad")
    if cal:
        marcas = [f"<span class='chip mk-ok'>calidad {esc(cal['nota'])} en "
                  f"{esc(ETIQUETA.get(cal['etapa'], cal['etapa']))}</span>"]
    else:
        marcas = ["<span class='chip mk-falta'>calidad sin revisar</span>"]
    for clave, nombre in (("aviso_slack", "aviso Slack"), ("aviso_correo", "aviso correo")):
        if c.get(clave):
            marcas.append(f"<span class='chip mk-{esc(c[clave])}'>{nombre} {esc(c[clave])}</span>")
    if c.get("horas"):
        etapas = ", ".join(ETIQUETA.get(h, h) for h in c["horas"])
        marcas.append(f"<span class='chip mk-ok'>horas: {esc(etapas)}</span>")
    return f"<div class='marcas'>{''.join(marcas)}</div>"


def _estado_html(item, extra=""):
    marcas = _marcas_html(item) if item["status"] != "entrada" else ""
    jira = (json.loads(item.get("checks") or "{}").get("jira") or {}).get("status")
    jira = f"<span class='chip mk-jira'>Jira: {esc(jira)}</span>" if jira else ""
    return (f"<span class='chip t-{esc(item['status'])}'>"
            f"{esc(ETIQUETA.get(item['status'], item['status']))}</span>{jira}{extra}{marcas}")


def _estados_html(t, pide):
    if not t["partes"]:
        return _estado_html(t, pide)
    filas = [(t["project"] or "principal", _estado_html(t, pide))]
    filas += [(p["project"], _estado_html(p)) for p in t["partes"]]
    return "".join(f"<div class='parte'><strong>{esc(nombre)}</strong>{html_estado}</div>"
                   for nombre, html_estado in filas)


def _sesion_html(s, now):
    rama = f" · <code>{esc(s['branch'])}</code>" if s["branch"] else ""
    return (f"<div class='sesline'><span class='chip ss-{esc(s['vista'])}'>"
            f"{esc(SESION.get(s['vista'], s['vista']))}</span>{esc(s['project'])}{rama}"
            f"<span class='ndate'>{esc(hace(s['last_seen'], now))}</span></div>")


def _fila_tarea(t, now):
    pide = " <span class='chip needs'>te necesita</span>" if t["needs_user"] else ""
    sesiones = ("".join(_sesion_html(s, now) for s in t["sesiones"])
                or "<span class='evdetail'>sin sesión abierta</span>")
    return (f"<tr data-projects='{esc(','.join(t['proyectos']))}' "
            f"data-status='{esc(t['status'])}' data-sprint='{esc(t['sprint'])}'>"
            f"<td><strong class='ref'>{esc(t['ref'])}</strong>"
            f"<div class='evdetail'>{esc(t['title'])}</div></td>"
            f"<td>{_estados_html(t, pide)}</td>"
            f"<td>{sesiones}</td>"
            f"<td class='ndate'>{esc(hace(t['actividad'], now))}</td></tr>")


def _tabla_tareas(data, now):
    filas = "".join(_fila_tarea(t, now) for t in data["tareas"] + data["cerradas"])
    tabla = ("<table class='tbl'><thead><tr><th>Tarea</th><th>Estado</th><th>Sesiones</th>"
             f"<th>Actividad</th></tr></thead><tbody>{filas}</tbody></table>") if filas else ""
    if not data["tareas"]:
        tabla += ("<p class='empty'>Sin tareas abiertas. Se crean solas cuando una sesión trabaja "
                  "en una rama o pedido con <code>RC-xxxx</code>, o con <code>task_upsert</code>."
                  "</p>")
    return tabla


def render(data, now=None):
    now = now or datetime.now()
    if data["te_necesitan"]:
        items = "".join(
            f"<tr data-projects='{esc(','.join(n['proyectos']))}'>"
            f"<td><strong class='ref'>{esc(n['ref'] or 'sin tarea')}</strong></td>"
            f"<td>{esc(', '.join(n['proyectos']))}</td><td>{esc(n['que'])}</td>"
            f"<td class='ndate'>{esc(hace(n['desde'], now))}</td></tr>"
            for n in data["te_necesitan"])
        necesitan = ("<table class='tbl'><thead><tr><th>Tarea</th><th>Proyecto</th>"
                     "<th>Qué necesita</th><th>Desde</th></tr></thead><tbody>"
                     f"{items}</tbody></table>")
    else:
        necesitan = "<p class='empty'>Nada esperando por ti.</p>"

    chips = "".join(f"<button type='button' class='chip t-{k}' data-estado='{k}' "
                    f"aria-pressed='false'>{esc(v)} <span>{data['por_estado'].get(k, 0)}</span></button>"
                    for k, v in ESTADOS)
    chips += f"<select id='fsprint' aria-label='Sprint'>{opciones_sprint(data)}</select>"
    tabla = _tabla_tareas(data, now)

    if data["sin_tarea"]:
        filas = "".join(
            f"<tr data-projects='{esc(s['project'])}'><td>{esc(s['project'])}</td>"
            f"<td><code>{esc(s['branch'])}</code></td>"
            f"<td><span class='chip ss-{esc(s['vista'])}'>"
            f"{esc(SESION.get(s['vista'], s['vista']))}</span></td>"
            f"<td class='ndate'>{esc(hace(s['last_seen'], now))}</td></tr>"
            for s in data["sin_tarea"])
        sueltas = ("<table class='tbl'><thead><tr><th>Proyecto</th><th>Rama</th><th>Estado</th>"
                   f"<th>Actividad</th></tr></thead><tbody>{filas}</tbody></table>")
    else:
        sueltas = "<p class='empty'>Todas las sesiones abiertas tienen tarea.</p>"

    return ("<h2>Te necesitan</h2>"
            "<p class='hint'>Tareas con algo pendiente de ti y sesiones esperando tu respuesta "
            "(permiso, duda, credencial).</p>"
            f"<div class='card'>{necesitan}</div>"
            "<h2>Tareas</h2>"
            f"<div class='statusbar'>{chips}</div>"
            f"<div class='card'>{tabla}</div>"
            "<h2>Sesiones sin tarea</h2>"
            "<p class='hint'>Sesiones abiertas en proyectos del hub sin <code>RC-xxxx</code> en la "
            "rama ni en el primer pedido.</p>"
            f"<div class='card'>{sueltas}</div>")
