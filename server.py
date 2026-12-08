"""Private Pomodoros API, built from scratch on Neon PostgreSQL."""
import csv, io, os, re, uuid, hmac
from datetime import date
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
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

pool = None

def env(name):
    value = os.getenv(name, "").strip().strip('"').strip("'")
    if not value: raise RuntimeError(f"Missing secure variable: {name}")
    return value
def db():
    global pool
    if pool is None: pool = ConnectionPool(conninfo=env("DATABASE_URL"), min_size=0, max_size=4, kwargs={"autocommit": True})
    return pool
def owner(): return env("POMODORO_ALLOWED_USER_ID")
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

@app.get("/api/sessions")
def list_sessions(): return {"sessions":records(owner())}

@app.post("/api/sessions/delete-all")
async def delete_all(request: Request):
    data = await request.json()
    code = str(data.get("code", ""))
    expected = env("POMODORO_DELETE_CODE")
    error = None
    deleted = 0
    with db().connection() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("INSERT INTO pomodoro.delete_attempts (owner_id) VALUES (%s) ON CONFLICT DO NOTHING", (owner(),))
        cur.execute("SELECT attempts, locked_until, locked_until > now() AS locked FROM pomodoro.delete_attempts WHERE owner_id=%s FOR UPDATE", (owner(),))
        attempt = cur.fetchone()
        if attempt["locked"]:
            error = (429, "Demasiados intentos. Esperá 15 minutos y volvé a intentar.")
        elif not hmac.compare_digest(code.encode(), expected.encode()):
            cur.execute("UPDATE pomodoro.delete_attempts SET attempts=CASE WHEN locked_until IS NOT NULL AND locked_until <= now() THEN 1 ELSE attempts+1 END, locked_until=CASE WHEN (CASE WHEN locked_until IS NOT NULL AND locked_until <= now() THEN 1 ELSE attempts+1 END) >= 5 THEN now()+interval '15 minutes' ELSE NULL END WHERE owner_id=%s", (owner(),))
            error = (403, "Código incorrecto.")
        else:
            cur.execute("UPDATE pomodoro.delete_attempts SET attempts=0, locked_until=NULL WHERE owner_id=%s", (owner(),))
            cur.execute("DELETE FROM pomodoro.study_sessions WHERE owner_id=%s", (owner(),))
            deleted = cur.rowcount
    if error: raise HTTPException(*error)
    return {"deleted": deleted}

@app.post("/api/sessions")
async def create_session(request: Request):
    owner_id=owner(); data=await request.json(); fecha,materia,cantidad,tiempo=valid(data)
    try: ident=str(uuid.UUID(str(data.get("id_estudio") or uuid.uuid4())))
    except ValueError: raise HTTPException(422,"Identificador inválido.")
    with db().connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("INSERT INTO pomodoro.study_sessions(id_estudio,owner_id,fecha,materia,cantidad,tiempo) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT (owner_id,id_estudio) DO NOTHING RETURNING id_estudio,fecha,materia,cantidad,tiempo", (ident,owner_id,fecha,materia,cantidad,tiempo)); row=cur.fetchone()
        if not row:
            cur.execute("SELECT id_estudio,fecha,materia,cantidad,tiempo FROM pomodoro.study_sessions WHERE owner_id=%s AND id_estudio=%s", (owner_id,ident)); row=cur.fetchone()
        return {"session":record(row)}
@app.put("/api/sessions/{ident}")
async def update_session(ident: str, request: Request):
    owner_id=owner(); fecha,materia,cantidad,tiempo=valid(await request.json())
    with db().connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("UPDATE pomodoro.study_sessions SET fecha=%s,materia=%s,cantidad=%s,tiempo=%s,updated_at=now() WHERE owner_id=%s AND id_estudio=%s RETURNING id_estudio,fecha,materia,cantidad,tiempo", (fecha,materia,cantidad,tiempo,owner_id,ident)); row=cur.fetchone()
        if not row: raise HTTPException(404,"No existe esa sesión.")
        return {"session":record(row)}
@app.delete("/api/sessions/{ident}")
def delete_session(ident: str):
    with db().connection() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM pomodoro.study_sessions WHERE owner_id=%s AND id_estudio=%s", (owner(),ident))
        if not cur.rowcount: raise HTTPException(404,"No existe esa sesión.")
    return {"deleted":True}
@app.get("/api/export/{kind}")
def export(kind: str):
    rows=records(owner()); headers=["IDEstudio","Fecha","Materia","cantidad","Tiempo","Total minutos"]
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
async def import_csv(file: UploadFile=File(...)):
    owner_id=owner()
    try: source=list(csv.DictReader((await file.read()).decode("utf-8-sig").splitlines()))
    except UnicodeDecodeError as error: raise HTTPException(422,"El archivo debe ser CSV UTF-8.") from error
    imported=updated=rejected=0
    with db().connection() as conn, conn.cursor() as cur:
        for row in source:
            try:
                ident=str(row.get("IDEstudio") or row.get("id_estudio") or "").strip(); fecha,materia,cantidad,tiempo=valid({"fecha":csv_date(row.get("Fecha") or row.get("fecha")),"materia":row.get("Materia") or row.get("materia"),"cantidad":row.get("cantidad") or row.get("Cantidad"),"tiempo":row.get("Tiempo") or row.get("tiempo")})
                if not ident: raise ValueError()
                cur.execute("SELECT 1 FROM pomodoro.study_sessions WHERE owner_id=%s AND id_estudio=%s",(owner_id,ident)); exists=cur.fetchone() is not None
                cur.execute("INSERT INTO pomodoro.study_sessions(id_estudio,owner_id,fecha,materia,cantidad,tiempo) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(owner_id,id_estudio) DO UPDATE SET fecha=excluded.fecha,materia=excluded.materia,cantidad=excluded.cantidad,tiempo=excluded.tiempo,updated_at=now()",(ident,owner_id,fecha,materia,cantidad,tiempo)); imported += not exists; updated += exists
            except Exception: rejected += 1
    return {"imported":imported,"updated":updated,"rejected":rejected}
