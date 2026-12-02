"""Carga una demostración local con cuentas y datos ficticios."""
import os
import secrets
from datetime import timedelta

from werkzeug.security import generate_password_hash

from app import create_app, db, now, today

DEMO_EMAIL = "demo@gymflow.example"


def main():
    if os.environ.get("FORCE_HTTPS") == "1" or os.environ.get("RENDER") == "true":
        raise SystemExit("La carga de demostración solo está disponible localmente.")
    app = create_app()
    accounts = []
    stamp = now().strftime("%Y-%m-%d %H:%M:%S")
    day = today()

    with app.app_context(), db() as con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT 1 FROM users WHERE email=?", (DEMO_EMAIL,)).fetchone():
            print("La demo ya existe. Usa otra ruta DATABASE_PATH para generar cuentas nuevas.")
            return

        def gym(name):
            return con.execute("INSERT INTO gyms(name,description,created_at) VALUES(?,?,?)",
                               (name, "Perfil ficticio para la presentación académica.", stamp)).lastrowid

        def account(gym_id, email, role, member_id=None):
            password = "Demo1-" + secrets.token_urlsafe(16)
            con.execute("INSERT INTO users(gym_id,email,password_hash,role,member_id,created_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (gym_id, email, generate_password_hash(password), role, member_id, stamp))
            accounts.append((role, email, password))

        first = gym("Gimnasio Demo")
        second = gym("Gimnasio Demo Alterno")
        plan = con.execute("INSERT INTO plans(gym_id,name,price,duration_days) VALUES(?,?,?,?)",
                           (first, "Mensual", 30000, 30)).lastrowid
        con.executemany("INSERT INTO plans(gym_id,name,price,duration_days) VALUES(?,?,?,?)",
                        ((first, "Trimestral", 80000, 90), (first, "Anual", 280000, 365),
                         (second, "Plan Alterno", 22000, 30)))
        for name, email, offset in (
            ("Socio Activo A", "socio@gymflow.example", -10),
            ("Socio Activo B", "socio-b@gymflow.example", -5),
            ("Socio Vencido", "socio-vencido@gymflow.example", -45),
        ):
            start = day + timedelta(days=offset)
            member_id = con.execute(
                "INSERT INTO members(gym_id,name,email,plan_id,start_date,end_date,consent_at,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (first, name, email, plan, start.isoformat(),
                 (start + timedelta(days=30)).isoformat(), stamp, stamp)).lastrowid
            if name == "Socio Activo A":
                account(first, email, "member", member_id)

        for name, hours, capacity in (("Yoga Demostración", 20, 1), ("Funcional Demostración", 44, 12)):
            con.execute("INSERT INTO classes(gym_id,name,trainer,starts_at,capacity) VALUES(?,?,?,?,?)",
                        (first, name, "Instructor Demo", (now() + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M"),
                         capacity))

        account(first, DEMO_EMAIL, "admin")
        account(first, "staff@gymflow.example", "staff")
        account(second, "alterno@gymflow.example", "admin")

    print("Cuentas ficticias para esta base local:")
    for role, email, password in accounts:
        print(f"{role}: {email} / {password}")


if __name__ == "__main__":
    main()
