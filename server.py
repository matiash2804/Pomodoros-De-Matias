"""Private Pomodoros API, built from scratch on Neon PostgreSQL."""
import base64, csv, hashlib, hmac, io, json, os, re, secrets, time, uuid
from datetime import date
from typing import Annotated
from fastapi import Cookie, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import StreamingResponse, FileResponse
from pathlib import Path
from openpyxl import Workbook
from psycopg_pool import ConnectionPool
from psycopg.rows import dict_row

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
@app.get("/")
def index(): return FileResponse(Path(__file__).parent / "index.html")

@app.get("/{asset}")
def static_asset(asset: str):
    if asset not in {"app.js", "styles.css", "Darkardo.jpg", "icon.svg", "manifest.json", "sw.js"}: raise HTTPException(404)
    return FileResponse(Path(__file__).parent / asset)

COOKIE, TTL = "pomodoro_session", 60 * 60 * 24 * 30
pool = None

def env(name):
    value = os.getenv(name, "").strip().strip('"').strip("'")
    if not value: raise RuntimeError(f"Missing secure variable: {name}")
    return value
def db():
    global pool
    if pool is None: pool = ConnectionPool(conninfo=env("DATABASE_URL"), min_size=0, max_size=4, kwargs={"autocommit": True})
    return pool
def sign(value): return hmac.new(env("POMODORO_SESSION_SECRET").encode(), value.encode(), hashlib.sha256).hexdigest()
def token(owner):
    raw = base64.urlsafe_b64encode(json.dumps({"sub":owner,"exp":int(time.time())+TTL},separators=(",",":")).encode()).decode().rstrip("=")
    return raw + "." + sign(raw)
def current(cookie):
    if not cookie or "." not in cookie: raise HTTPException(401, "Iniciá sesión para continuar.")
    raw, signature = cookie.rsplit(".", 1)
    if not hmac.compare_digest(sign(raw), signature): raise HTTPException(401, "La sesión no es válida.")
    try: payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw)%4)))
    except Exception as error: raise HTTPException(401, "La sesión no es válida.") from error
    if payload.get("exp",0) < time.time() or payload.get("sub") != env("POMODORO_ALLOWED_USER_ID"): raise HTTPException(401, "La sesión venció.")
    return payload["sub"]
def record(row):
    row["fecha"] = row["fecha"].isoformat(); row["cantidad"] = int(row["cantidad"]); row["tiempo"] = int(row["tiempo"]); row["total_minutos"] = row["cantidad"] * row["tiempo"]
    return row
def valid(data):
    try:
        fecha, materia = date.fromisoformat(str(data["fecha"])), str(data["materia"]).strip()
        cantidad, tiempo = int(data["cantidad"]), int(data["tiempo"])
    except (KeyError, TypeError, ValueError) as error: raise HTTPException(422, "Completá fecha, materia, ciclos y minutos correctamente.") from error
    if not materia or len(materia)>100 or not 1<=cantidad<=100 or not 1<=tiempo<=240: raise HTTPException(422, "Los valores de la sesión no son válidos.")
    return fecha.isoformat(), materia, cantidad, tiempo
def records(owner):
    with db().connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT id_estudio,fecha,materia,cantidad,tiempo FROM pomodoro.study_sessions WHERE owner_id=%s ORDER BY fecha DESC,id_estudio DESC", (owner,))
        return [record(row) for row in cur.fetchall()]

@app.get("/api/auth/session")
def auth_session(pomodoro_session: Annotated[str|None,Cookie()] = None):
    try: current(pomodoro_session); return {"authenticated":True}
    except HTTPException: return {"authenticated":False}
@app.post("/api/auth/login")
async def login(request: Request, response: Response):
    if not secrets.compare_digest(str((await request.json()).get("password", "")), env("POMODORO_ACCESS_PASSWORD")): raise HTTPException(401, "Contraseña incorrecta.")
    response.set_cookie(COOKIE, token(env("POMODORO_ALLOWED_USER_ID")), max_age=TTL, httponly=True, secure=True, samesite="strict", path="/")
    return {"authenticated":True}
@app.post("/api/auth/logout")
def logout(response: Response): response.delete_cookie(COOKIE,path="/"); return {"authenticated":False}
@app.get("/api/sessions")
def list_sessions(pomodoro_session: Annotated[str|None,Cookie()] = None): return {"sessions":records(current(pomodoro_session))}
@app.post("/api/sessions")
async def create_session(request: Request, pomodoro_session: Annotated[str|None,Cookie()] = None):
    owner=current(pomodoro_session); data=await request.json(); fecha,materia,cantidad,tiempo=valid(data)
    try: ident=str(uuid.UUID(str(data.get("id_estudio") or uuid.uuid4())))
    except ValueError: raise HTTPException(422,"Identificador inválido.")
    with db().connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("INSERT INTO pomodoro.study_sessions(id_estudio,owner_id,fecha,materia,cantidad,tiempo) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT (owner_id,id_estudio) DO NOTHING RETURNING id_estudio,fecha,materia,cantidad,tiempo", (ident,owner,fecha,materia,cantidad,tiempo)); row=cur.fetchone()
        if not row:
            cur.execute("SELECT id_estudio,fecha,materia,cantidad,tiempo FROM pomodoro.study_sessions WHERE owner_id=%s AND id_estudio=%s", (owner,ident)); row=cur.fetchone()
        return {"session":record(row)}
@app.put("/api/sessions/{ident}")
async def update_session(ident: str, request: Request, pomodoro_session: Annotated[str|None,Cookie()] = None):
    owner=current(pomodoro_session); fecha,materia,cantidad,tiempo=valid(await request.json())
    with db().connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("UPDATE pomodoro.study_sessions SET fecha=%s,materia=%s,cantidad=%s,tiempo=%s,updated_at=now() WHERE owner_id=%s AND id_estudio=%s RETURNING id_estudio,fecha,materia,cantidad,tiempo", (fecha,materia,cantidad,tiempo,owner,ident)); row=cur.fetchone()
        if not row: raise HTTPException(404,"No existe esa sesión.")
        return {"session":record(row)}
@app.delete("/api/sessions/{ident}")
def delete_session(ident: str, pomodoro_session: Annotated[str|None,Cookie()] = None):
    with db().connection() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM pomodoro.study_sessions WHERE owner_id=%s AND id_estudio=%s", (current(pomodoro_session),ident))
        if not cur.rowcount: raise HTTPException(404,"No existe esa sesión.")
    return {"deleted":True}
@app.get("/api/export/{kind}")
def export(kind: str, pomodoro_session: Annotated[str|None,Cookie()] = None):
    rows=records(current(pomodoro_session)); headers=["IDEstudio","Fecha","Materia","cantidad","Tiempo","Total minutos"]
    values=[[r["id_estudio"],r["fecha"],r["materia"],r["cantidad"],r["tiempo"],r["total_minutos"]] for r in rows]
    if kind=="csv":
        out=io.StringIO(); writer=csv.writer(out); writer.writerow(headers); writer.writerows(values)
        return StreamingResponse(iter(["\ufeff"+out.getvalue()]),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=pomodoro-sesiones.csv"})
    if kind=="xlsx":
        book=Workbook(); sheet=book.active; sheet.title="Sesiones"; sheet.append(headers)
        for value in values: sheet.append(value)
        out=io.BytesIO(); book.save(out); out.seek(0)
        return StreamingResponse(out,media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":"attachment; filename=pomodoro-sesiones.xlsx"})
    raise HTTPException(404,"Exportación desconocida.")
def csv_date(value):
    value=str(value or "").strip()
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}",value): day,month,year=value.split("/"); return f"{year}-{month}-{day}"
    return value
@app.post("/api/import/csv")
async def import_csv(file: UploadFile=File(...), pomodoro_session: Annotated[str|None,Cookie()] = None):
    owner=current(pomodoro_session)
    try: source=list(csv.DictReader((await file.read()).decode("utf-8-sig").splitlines()))
    except UnicodeDecodeError as error: raise HTTPException(422,"El archivo debe ser CSV UTF-8.") from error
    imported=updated=rejected=0
    with db().connection() as conn, conn.cursor() as cur:
        for row in source:
            try:
                ident=str(row.get("IDEstudio") or row.get("id_estudio") or "").strip(); fecha,materia,cantidad,tiempo=valid({"fecha":csv_date(row.get("Fecha") or row.get("fecha")),"materia":row.get("Materia") or row.get("materia"),"cantidad":row.get("cantidad") or row.get("Cantidad"),"tiempo":row.get("Tiempo") or row.get("tiempo")})
                if not ident: raise ValueError()
                cur.execute("SELECT 1 FROM pomodoro.study_sessions WHERE owner_id=%s AND id_estudio=%s",(owner,ident)); exists=cur.fetchone() is not None
                cur.execute("INSERT INTO pomodoro.study_sessions(id_estudio,owner_id,fecha,materia,cantidad,tiempo) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(owner_id,id_estudio) DO UPDATE SET fecha=excluded.fecha,materia=excluded.materia,cantidad=excluded.cantidad,tiempo=excluded.tiempo,updated_at=now()",(ident,owner,fecha,materia,cantidad,tiempo)); imported += not exists; updated += exists
            except Exception: rejected += 1
    return {"imported":imported,"updated":updated,"rejected":rejected}
