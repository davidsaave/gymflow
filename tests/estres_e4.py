"""Prueba de estrés E4. Ejecutar desde la raíz con python -m tests.estres_e4."""
import csv
import hashlib
import os
import platform
import socket
import tempfile
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from math import ceil
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from app import create_app, db, today
from tests.rendimiento import PreserveRedirect, seed, server_for

LEVELS = (32, 48, 64, 96, 128)
VOLUMES = (10000, 100000)
OUT = Path("docs/evidencias")
TOKEN = "csrf-estres-local"


def sample(url, cookie, member):
    path = "/checkin" if member else "/dashboard"
    data = urlencode({"csrf_token": TOKEN, "member_id": member}).encode() if member else None
    req = Request(url+path, data=data, headers={"Cookie":cookie})
    expected = 302 if member else 200
    start = perf_counter()
    try:
        with build_opener(PreserveRedirect()).open(req, timeout=12) as response:
            response.read()
            status = "correcta" if response.status == expected else "http"
    except HTTPError:
        status = "http"
    except (TimeoutError, socket.timeout):
        status = "timeout"
    except URLError as exc:
        status = "timeout" if isinstance(exc.reason, TimeoutError) else "transporte"
    except OSError:
        status = "transporte"
    return (perf_counter()-start)*1000, status


def main():
    fields=("escenario","socios","clientes","solicitudes","media_ms","p95_ms","p99_ms",
            "req_s","errores_http","timeouts","transporte","escrituras_esperadas",
            "filas_observadas","auditorias_observadas","cumple")
    with tempfile.TemporaryDirectory() as tmp, (OUT/"estres-e4.csv").open("w", newline="", encoding="utf8") as output:
        app=create_app({"DATABASE":str(Path(tmp)/"stress.db")})
        client=app.test_client()
        with client.session_transaction() as session:
            session.update(uid=1, csrf=TOKEN, account=hashlib.sha256(b"sin-login").hexdigest())
        cookie="session="+client.get_cookie("session").value
        writer=csv.writer(output)
        writer.writerow(fields)
        with server_for(app) as url, app.app_context():
            con=db()
            with con:
                con.execute("INSERT INTO gyms(id,name,created_at) VALUES(1,'Estres E4','2026-01-01')")
                con.execute("INSERT INTO plans VALUES(1,1,'Ficticio',100,30)")
                con.execute("INSERT INTO users(gym_id,email,password_hash,role,created_at) "
                            "VALUES(1,'estres@example.invalid','sin-login','admin','2026-01-01')")
            previous=used=0
            def counts():
                return (con.execute("SELECT count(*) FROM checkins WHERE gym_id=1 AND day=?",
                                    (today().isoformat(),)).fetchone()[0],
                        con.execute("SELECT count(*) FROM audit_log WHERE action='checkin'").fetchone()[0])
            for volume in VOLUMES:
                seed(con,volume,previous)
                previous=volume
                for scenario in ("dashboard","asistencia"):
                    for clients in LEVELS:
                        size=clients*2
                        writes=size if scenario=="asistencia" else 0
                        members=[i for i in range(used+1,used+2*size+1) if i%5][:size] if writes else [None]*size
                        if writes:
                            used=members[-1]
                        before=counts()
                        start=perf_counter()
                        with ThreadPoolExecutor(max_workers=clients) as pool:
                            results=list(pool.map(lambda m:sample(url,cookie,m), members))
                        elapsed=perf_counter()-start
                        timings=sorted(t for t,_ in results)
                        p95,p99=(timings[ceil(size*p)-1] for p in (.95,.99))
                        errors,timeouts,transport=(sum(s==kind for _,s in results) for kind in ("http","timeout","transporte"))
                        after=counts()
                        observed,audits=(a-b for a,b in zip(after,before))
                        stop=bool(errors or timeouts or transport or observed!=writes or audits!=writes)
                        yes=not stop and p95<=4000 and p99<=8000
                        writer.writerow((scenario,volume,clients,size,round(sum(timings)/size,2),
                                         round(p95,2),round(p99,2),round(size/elapsed,2),errors,timeouts,
                                         transport,writes,observed,audits,"Sí" if yes else "No"))
                        output.flush()
                        print(scenario,volume,clients,round(p95,2),yes,flush=True)
                        if stop:
                            break
    (OUT/"estres-e4-entorno.txt").write_text(
        f"{platform.platform()} | {platform.processor()} | {os.cpu_count()} CPU lógicas | "
        f"Python {platform.python_version()} | Flask {version('flask')} | Werkzeug {version('werkzeug')}\n"
        "Servidor multihilo en loopback y SQLite temporal. El generador y el servidor comparten equipo.\n",
        encoding="utf8")


if __name__=="__main__":
    main()
