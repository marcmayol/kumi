"""Canales de Kumi: por dónde entra el trabajo y por dónde habla con las personas.

Un canal sirve para cuatro cosas: entrar tareas, avisar, preguntar y pedir la aprobación de una PR humana.
En `kumi.toml`, `[enrutado]` dice por qué canales va cada tipo de mensaje:

    aviso      publicado, parado, rollback…
    terminada  una tarea publicada (si no está en [enrutado], va por los canales de `aviso`)
    pr_humana  algo listo para producción que espera un sí
    pregunta   una decisión que solo puede tomar una persona (propuestas de regla, choques…)
    cliente    el aviso al cliente, si el proyecto lo pide

Canales de serie (sin dependencias):
    escritorio  notificación del sistema (Windows, macOS, Linux)                      solo avisa
    telegram    bot: avisa, con botones Aprobar/Rechazar; `kumi escuchar` recibe   ida y vuelta
    discord     webhook de un canal                                                    solo avisa
    ntfy        un tema de ntfy.sh o de un servidor propio                             solo avisa
    app         la app del humano, a través de una API de webhooks (n8n…)              ida y vuelta
    correo      SMTP                                                                   solo avisa
    notion      bases de datos de tareas e ideas (recepcion.py)                        ida y vuelta

Seguridad: un mensaje que entra por un canal es un dato, no una orden. Aprobar o rechazar solo vale si
viene de un id que esté en `aprobadores` de ese canal.
"""
from __future__ import annotations

import json
import os
import smtplib
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path

from .config import CFG


def _secreto(c: dict, clave: str) -> str:
    """Los secretos no van en el toml: el toml dice en qué variable de entorno (`<clave>_env`) o en qué
    fichero fuera del repo (`<clave>_archivo`) están."""
    if c.get(f"{clave}_env"):
        return os.environ.get(c[f"{clave}_env"], "")
    if c.get(f"{clave}_archivo"):
        try:
            return Path(os.path.expandvars(os.path.expanduser(c[f"{clave}_archivo"]))).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return str(c.get(clave, ""))


def _http(url: str, datos: dict | bytes | None = None, cabeceras: dict | None = None, timeout: int = 40) -> dict:
    cuerpo = datos if isinstance(datos, bytes) or datos is None else json.dumps(datos).encode()
    req = urllib.request.Request(url, data=cuerpo, method="POST" if cuerpo is not None else "GET",
                                 headers={"content-type": "application/json", **(cabeceras or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        texto = r.read().decode("utf-8", errors="replace")
    try:
        return json.loads(texto) if texto else {}
    except json.JSONDecodeError:
        return {"texto": texto}


# --- Envío ----------------------------------------------------------------------------------

def escritorio(c: dict, asunto: str, cuerpo: str, **_) -> None:
    titulo = f"Kumi: {asunto[:80]}"
    if sys.platform == "win32":
        t = titulo.replace("'", "''")
        ps = ("[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
              "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(1);"
              f"$x.GetElementsByTagName('text')[0].AppendChild($x.CreateTextNode('{t}'))|Out-Null;"
              "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Kumi').Show([Windows.UI.Notifications.ToastNotification]::new($x))")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    elif sys.platform == "darwin":
        subprocess.run(["osascript", "-e", f"display notification {json.dumps(cuerpo[:200])} with title {json.dumps(titulo)}"],
                       capture_output=True)
    else:
        subprocess.run(["notify-send", titulo, cuerpo[:300]], capture_output=True)


def telegram(c: dict, asunto: str, cuerpo: str, tipo: str = "aviso", tarea: str | None = None, **_) -> None:
    token = _secreto(c, "token")
    if not token or not c.get("chat"):
        raise RuntimeError("telegram: falta `token_env` o `chat`")
    datos = {"chat_id": c["chat"], "text": f"*{asunto}*\n\n{cuerpo}"[:4000], "parse_mode": "Markdown",
             "disable_web_page_preview": True}
    if tipo == "pr_humana" and tarea:
        datos["reply_markup"] = {"inline_keyboard": [[
            {"text": "✅ Aprobar y publicar", "callback_data": f"aprobar:{tarea}"},
            {"text": "✏️ Pedir cambios", "callback_data": f"cambios:{tarea}"}]]}
    try:
        _http(f"https://api.telegram.org/bot{token}/sendMessage", datos)
    except urllib.error.HTTPError:
        datos.pop("parse_mode")                   # un * o _ suelto en el texto rompe el Markdown
        _http(f"https://api.telegram.org/bot{token}/sendMessage", datos)


def discord(c: dict, asunto: str, cuerpo: str, tipo: str = "aviso", tarea: str | None = None, **_) -> None:
    url = _secreto(c, "webhook")
    if not url:
        raise RuntimeError("discord: falta `webhook_env`")
    pie = (f"\n\nAprobar: `kumi aprobar {tarea}` · Cambios: `kumi rechazar {tarea} \"…\"`"
           if tipo == "pr_humana" and tarea else "")
    _http(url, {"username": "Kumi", "content": f"**{asunto}**\n{cuerpo}{pie}"[:1990]})


def ntfy(c: dict, asunto: str, cuerpo: str, tipo: str = "aviso", **_) -> None:
    url = f"{c.get('servidor', 'https://ntfy.sh').rstrip('/')}/{c['tema']}"
    cab = {"Title": f"Kumi: {asunto}"[:200].encode("ascii", "ignore").decode(), "content-type": "text/plain",
           **({"Priority": "high"} if tipo in ("pr_humana", "pregunta") else {})}
    tok = _secreto(c, "token")
    if tok:
        cab["Authorization"] = f"Bearer {tok}"
    _http(url, cuerpo.encode("utf-8"), cab)


def correo(c: dict, asunto: str, cuerpo: str, para: str | None = None, **_) -> None:
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = f"Kumi: {asunto}", c["de"], para or c["a"]
    m.set_content(cuerpo)
    with smtplib.SMTP(c["servidor"], int(c.get("puerto", 587)), timeout=30) as s:
        s.starttls()
        if c.get("usuario"):
            s.login(c["usuario"], _secreto(c, "clave"))
        s.send_message(m)


# --- App: la app del humano, con una API de webhooks (p. ej. un flujo de n8n) ----------------------------
#
#   [canales.app]
#   base = "https://<vps>/webhook/kumi-tasks"
#   clave_archivo = "%LOCALAPPDATA%/Kumi/kumi_tasks_clave"   # cabecera X-Kumi-Clave; nunca en el repo
#   abrir_pr = true          # en las PR humanas, subir la rama y abrir la PR en GitHub para verla en el móvil
#
# Kumi solo hace peticiones de salida: POST /eventos para avisar, GET /respuestas para recoger lo que el
# humano contestó en la app y POST /respuestas/recogida cuando ya lo ha aplicado. Quien tiene la clave
# puede aprobar: la clave hace de lista de aprobadores.

TIPO_APP = {"pr_humana": "pr", "pregunta": "pregunta", "terminada": "terminada"}
DIFF_MAX = 190_000                  # lo que n8n guarda en Notion; mandar más es gastar red


class AppError(RuntimeError):
    pass


def app_activa(c: dict) -> bool:
    """Un canal «app» sin `base` o sin clave está apagado: no avisa ni recoge, y no cuenta como fallo."""
    return bool(str(c.get("base", "")).strip() and _secreto(c, "clave"))


def _app(c: dict, ruta: str, datos: dict | None = None):
    base, clave = str(c.get("base", "")).rstrip("/"), _secreto(c, "clave")
    if not base or not clave:
        raise AppError("falta `base` o la clave (`clave_archivo` o `clave_env`)")
    req = urllib.request.Request(f"{base}/{ruta}", data=None if datos is None else json.dumps(datos).encode(),
                                 method="GET" if datos is None else "POST",
                                 headers={"content-type": "application/json", "X-Kumi-Clave": clave,
                                          "user-agent": "kumi"})
    with urllib.request.urlopen(req, timeout=60) as r:
        texto = r.read().decode("utf-8", errors="replace").strip()
    # Si el flujo de n8n se rompe a mitad (p. ej. sin acceso a Notion) responde 200 con el cuerpo vacío.
    if not texto:
        raise AppError(f"{ruta} respondió vacío (¿n8n sin acceso a Notion?)")
    try:
        return json.loads(texto)
    except json.JSONDecodeError as e:
        raise AppError(f"{ruta} no devolvió JSON: {texto[:200]}") from e


def app(c: dict, asunto: str, cuerpo: str, tipo: str = "aviso", tarea: str | None = None,
        datos: dict | None = None, **_) -> None:
    """Crea el aviso en la app (una fila de «PRs de Kumi»). Solo PR humanas, preguntas y tareas terminadas."""
    if tipo not in TIPO_APP or not app_activa(c):
        return
    ev = {"kumiId": tarea, "tipo": TIPO_APP[tipo], "titulo": asunto[:200], "resumen": cuerpo[:4000], **(datos or {})}
    if ev.get("diff") and len(ev["diff"]) > DIFF_MAX:
        ev["diff"] = ev["diff"][:DIFF_MAX] + "\n… (diff recortado)"
    r = _app(c, "eventos", {k: v for k, v in ev.items() if v not in (None, "", [], {})})
    if not (isinstance(r, dict) and r.get("ok")):
        raise AppError(f"/eventos no confirmó el aviso: {str(r)[:200]}")


def respuestas_app(c: dict) -> list[dict]:
    """Lo que el humano ha contestado en la app y Kumi aún no ha recogido."""
    r = _app(c, "respuestas")
    if isinstance(r, dict):              # n8n devuelve un objeto suelto cuando solo hay uno
        r = r.get("respuestas", [r] if r.get("id") else [])
    return [x for x in r if isinstance(x, dict) and x.get("id") and x.get("accion")]


def recoger_app(aplicar) -> list[str]:
    """Una pasada por todos los canales «app»: `aplicar(respuesta)` y, si no falla, se marca como recogida.
    Si falla, no se marca y se reintenta en la siguiente pasada. Devuelve lo que no se pudo aplicar."""
    fallos = []
    for nombre, c in CFG.canales.items():
        if (c or {}).get("tipo", nombre) != "app" or not app_activa(c):
            continue
        try:
            pendientes = respuestas_app(c)
        except Exception as e:  # noqa: BLE001 — un canal caído no para la recepción
            fallos.append(f"{nombre}: {e}")
            continue
        for r in pendientes:
            try:
                aplicar(r)
                _app(c, "respuestas/recogida", {"id": r["id"]})
            except Exception as e:  # noqa: BLE001
                fallos.append(f"{nombre} {r.get('kumiId')} {r.get('accion')}: {e}")
    if fallos:
        print("[kumi] respuestas de la app sin aplicar: " + "; ".join(fallos), file=sys.stderr)
    return fallos


ENVIO = {"escritorio": escritorio, "telegram": telegram, "discord": discord, "ntfy": ntfy, "correo": correo, "app": app}


def rutas(tipo: str) -> list[str]:
    """Los canales de un tipo de mensaje. `terminada` es un aviso más si no tiene enrutado propio."""
    if tipo == "terminada" and "terminada" not in CFG.enrutado:
        return list(CFG.enrutado.get("aviso", []))
    return list(CFG.enrutado.get(tipo, []))


def quiere_pr_github(tipo: str) -> bool:
    """¿Algún canal de este tipo de mensaje quiere la PR abierta en GitHub (`abrir_pr`)?"""
    return any((CFG.canales.get(n) or {}).get("abrir_pr") for n in rutas(tipo))


def avisar(tipo: str, asunto: str, cuerpo: str, tarea: str | None = None, para: str | None = None,
           datos: dict | None = None) -> list[str]:
    """Manda el mensaje por los canales que `[enrutado]` asigna a su tipo. Devuelve los que fallaron.
    `datos` son los campos estructurados (proyecto, rama, riesgo, diff, enlace…) que usan los canales que
    los entienden (la app); los demás los ignoran."""
    fallos = []
    for nombre in rutas(tipo):
        c = CFG.canales.get(nombre)
        clase = (c or {}).get("tipo", nombre)
        if c is None or clase not in ENVIO:
            fallos.append(f"{nombre}: canal no configurado")
            continue
        try:
            ENVIO[clase](c, asunto, cuerpo, tipo=tipo, tarea=tarea, para=para, datos=datos)
        except Exception as e:  # noqa: BLE001 — un canal caído no para la tarea
            fallos.append(f"{nombre}: {e}")
    if fallos:
        print("[kumi] avisos que no salieron: " + "; ".join(fallos), file=sys.stderr)
    return fallos


# --- Recepción por Telegram ------------------------------------------------------------------

def escuchar_telegram(manejar, una_vez: bool = False) -> None:
    """Long polling de un bot de Telegram (no necesita IP pública). `manejar(orden, args, responder)`.

    Órdenes que entiende (solo de los ids de `aprobadores`):
        botones Aprobar / Pedir cambios de una PR humana
        /aprobar <id>          /rechazar <id> <qué cambiar>
        /tarea <proyecto> <texto>       /estado
        respuesta (reply) a un mensaje de «Pedir cambios» con lo que hay que cambiar
    """
    nombre = next((n for n, c in CFG.canales.items() if c.get("tipo", n) == "telegram"), None)
    if not nombre:
        raise SystemExit("No hay ningún canal de Telegram en kumi.toml")
    c = CFG.canales[nombre]
    token = _secreto(c, "token")
    base = f"https://api.telegram.org/bot{token}"
    aprobadores = {str(x) for x in c.get("aprobadores", [])}
    desplazamiento = None
    pendiente_cambios: dict[str, str] = {}       # chat → tarea a la que se le piden cambios

    def responder(chat, texto):
        try:
            _http(f"{base}/sendMessage", {"chat_id": chat, "text": texto[:4000]})
        except Exception:  # noqa: BLE001
            pass

    while True:
        q = {"timeout": 50, **({"offset": desplazamiento} if desplazamiento else {})}
        try:
            d = _http(f"{base}/getUpdates?{urllib.parse.urlencode(q)}", timeout=70)
        except Exception as e:  # noqa: BLE001
            print(f"[kumi] telegram: {e}", file=sys.stderr)
            if una_vez:
                return
            continue
        for u in d.get("result", []):
            desplazamiento = u["update_id"] + 1
            if "callback_query" in u:
                cq = u["callback_query"]
                quien, chat = str(cq["from"]["id"]), cq["message"]["chat"]["id"]
                _http(f"{base}/answerCallbackQuery", {"callback_query_id": cq["id"]})
                if quien not in aprobadores:
                    responder(chat, "No estás en la lista de aprobadores de Kumi.")
                    continue
                accion, _, tid = cq.get("data", "").partition(":")
                if accion == "aprobar":
                    manejar("aprobar", [tid], lambda t, ch=chat: responder(ch, t))
                elif accion == "cambios":
                    pendiente_cambios[str(chat)] = tid
                    responder(chat, f"¿Qué hay que cambiar en {tid}? Contesta con el texto.")
                continue
            msg = u.get("message") or {}
            texto, chat = (msg.get("text") or "").strip(), msg.get("chat", {}).get("id")
            quien = str(msg.get("from", {}).get("id"))
            if not texto or chat is None:
                continue
            if quien not in aprobadores:
                responder(chat, "No estás en la lista de aprobadores de Kumi.")
                continue
            r = lambda t, ch=chat: responder(ch, t)  # noqa: E731
            if str(chat) in pendiente_cambios and not texto.startswith("/"):
                manejar("rechazar", [pendiente_cambios.pop(str(chat)), texto], r)
            elif texto.startswith("/aprobar"):
                manejar("aprobar", texto.split()[1:2], r)
            elif texto.startswith("/rechazar"):
                partes = texto.split(maxsplit=2)
                manejar("rechazar", partes[1:3], r)
            elif texto.startswith("/tarea"):
                partes = texto.split(maxsplit=2)
                manejar("tarea", partes[1:3], r)
            elif texto.startswith("/estado"):
                manejar("estado", [], r)
            else:
                responder(chat, "Órdenes: /tarea <proyecto> <texto> · /aprobar <id> · /rechazar <id> <qué cambiar> · /estado")
        if una_vez:
            return
