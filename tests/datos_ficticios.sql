-- Datos independientes para una base vacía inicializada por Flask.
INSERT INTO gyms (id, name, created_at) VALUES (1, 'Gym Ficticio', '2026-01-01');
INSERT INTO plans (id, gym_id, name, price, duration_days) VALUES (1, 1, 'Mensual', 30000, 30);
INSERT INTO members (id,gym_id,name,email,plan_id,start_date,end_date,consent_at,created_at)
VALUES (1,1,'Socio Ficticio','socio@example.invalid',1,'2026-01-01','2026-01-31','2026-01-01','2026-01-01');
