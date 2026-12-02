"""Carga HTTP progresiva contra GymFlow con datos ficticios y SQLite temporal."""
import csv
import hashlib
import os
import platform
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from importlib.metadata import version
from math import ceil
from pathlib import Path
from threading import Thread
from time import perf_counter
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from werkzeug.serving import WSGIRequestHandler, make_server

from app import create_app, db, today


class QuietHandler(WSGIRequestHandler):
    def log(self, *_args, **_kwargs):
        pass


class PreserveRedirect(HTTPRedirectHandler):
    def http_error_302(self, _request, response, _status, _reason, _headers):
        return response


@contextmanager
def server_for(app):
    server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def seed(con, count, already_added):
    day = today()
    with con:
        con.executemany(
            "INSERT INTO members VALUES(?,1,?,?,'',1,?,?,?,?)",
            ((i, f"Socio QA {i:06}", f"qa{i}@example.invalid", day.isoformat(),
              (day + timedelta(days=-1 if i % 5 == 0 else i % 40)).isoformat(),
              day.isoformat(), day.isoformat()) for i in range(already_added + 1, count + 1)))
        con.executemany("INSERT INTO checkins(gym_id,member_id,day,ts) VALUES(1,?,?,'09:00')",
                        ((i, (day - timedelta(days=i % 7 + 1)).isoformat())
                         for i in range(already_added + 1, count + 1, 5)))


def sample(url, cookie, token, path, fields, expected):
    form = urlencode({"csrf_token": token, **fields}).encode() if fields is not None else None
    req = Request(url + path, data=form, headers={"Cookie": cookie})
    start = perf_counter()
    try:
        with build_opener(PreserveRedirect()).open(req, timeout=12) as response:
            response.read()
            status = response.status
    except URLError as error:
        status = getattr(error, "code", 0)
    except OSError:
        status = 0
    return (perf_counter() - start) * 1000, status, status == expected


def main():
    folder = Path("docs/evidencias")
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, (folder / "rendimiento.csv").open(
        "w", newline="", encoding="utf8"
    ) as output:
        app = create_app({"DATABASE": str(Path(tmp) / "load.db")})
        client = app.test_client()
        token = "csrf-carga-local"
        with client.session_transaction() as session:
            session.update(uid=1, csrf=token, account=hashlib.sha256(b"sin-login").hexdigest())
        cookie = "session=" + client.get_cookie("session").value
        with server_for(app) as url, app.app_context():
            con = db()
            with con:
                con.execute("INSERT INTO gyms(id,name,created_at) VALUES(1,'Gym Carga','2026-01-01')")
                con.execute("INSERT INTO plans VALUES(1,1,'Plan ficticio',100,30)")
                con.execute("INSERT INTO users(gym_id,email,password_hash,role,created_at) "
                            "VALUES(1,'carga@example.invalid','sin-login','admin','2026-01-01')")
            writer = csv.writer(output)
            writer.writerow(("escenario", "socios", "usuarios_concurrentes", "solicitudes", "media_ms",
                             "p50_ms", "p95_ms", "p99_ms", "solicitudes_s", "errores",
                             "tasa_error_pct", "efectos_esperados", "efectos_observados", "http"))
            previous = checked = 0
            for count in (10000, 100000):
                seed(con, count, previous)
                previous = count
                scenarios = (
                    ("socios", "/members?q=QA&status=active", None),
                    ("dashboard", "/dashboard", None),
                    ("asistencia_formulario", "/checkin", None),
                    ("asistencia_registro", "/checkin", "checkin"),
                    ("reserva", "", "booking_create"),
                    ("membresia_renovacion", "", "member_renew"),
                    ("chatbot", "/gyms/1/api/chatbot/faqs", None),
                )
                for name, path, action in scenarios:
                    for workers in (1, 4, 8, 16, 24, 32):
                        samples = 96
                        if action == "booking_create":
                            with con:
                                cid = con.execute(
                                    "INSERT INTO classes(gym_id,name,trainer,starts_at,capacity) "
                                    "VALUES(1,'Clase QA','Instructor QA','2099-01-01 10:00',100)"
                                ).lastrowid
                        members = range(checked + 1, checked + samples * 2)
                        ids = [i for i in members if i % 5][:samples]
                        before = con.execute("SELECT count(*) FROM audit_log WHERE action=?", (action,)).fetchone()[0]
                        def send(member):
                            if action == "checkin":
                                request_path, fields = path, {"member_id": member}
                            elif action == "booking_create":
                                request_path, fields = f"/classes/{cid}/book", {"member_id": member}
                            elif action == "member_renew":
                                request_path, fields = f"/members/{member}/renew", {"plan_id": 1}
                            else:
                                request_path, fields = path, None
                            return sample(url, cookie, token, request_path, fields, 302 if action else 200)

                        start = perf_counter()
                        with ThreadPoolExecutor(workers) as pool:
                            results = list(pool.map(send, ids))
                        elapsed = perf_counter() - start
                        effects = con.execute("SELECT count(*) FROM audit_log WHERE action=?",
                                              (action,)).fetchone()[0] - before
                        if action == "checkin":
                            checked = ids[-1]
                        timings = sorted(duration for duration, _, _ in results)
                        errors = sum(not ok for _, _, ok in results)
                        expected = samples if action else 0
                        http = {status: sum(r[1] == status for r in results)
                                for status in sorted({r[1] for r in results})}
                        writer.writerow((name, count, workers, samples,
                                         round(sum(timings) / samples, 2),
                                         *(round(timings[ceil(samples * p) - 1], 2) for p in (.50, .95, .99)),
                                         round(samples / elapsed, 2), errors, round(100 * errors / samples, 2),
                                         expected, effects, str(http)))
                        output.flush()
                        if errors or expected != effects:
                            break
    (folder / "rendimiento-entorno.txt").write_text(
        f"{platform.platform()} | Python {platform.python_version()} | {os.cpu_count()} CPU lógicas | "
        f"{platform.processor()} | Flask {version('flask')} | Werkzeug {version('werkzeug')}\n"
        "HTTP loopback, Flask/Werkzeug multihilo, SQLite temporal local, una sesión ya autenticada. "
        "Los clientes no siguen redirecciones para distinguir el costo de escritura. "
        "Las series llegan hasta 32 clientes; se corta la progresión al observar errores o efectos perdidos. "
        "Los máximos son observados para estas series, sin extrapolación a producción.\n",
        encoding="utf8",
    )


if __name__ == "__main__":
    main()
