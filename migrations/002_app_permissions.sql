DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gymflow_app') THEN
        CREATE ROLE gymflow_app LOGIN NOINHERIT NOBYPASSRLS;
    END IF;
END
$$;
ALTER ROLE gymflow_app SET search_path TO gymflow, pg_catalog;
REVOKE ALL ON SCHEMA gymflow FROM PUBLIC;
DO $$
DECLARE
    api_role TEXT;
    parent_role TEXT;
    table_name TEXT;
    sequence_name TEXT;
BEGIN
    FOR parent_role IN
        SELECT parent.rolname
        FROM pg_auth_members membership
        JOIN pg_roles parent ON parent.oid = membership.roleid
        WHERE membership.member = (SELECT oid FROM pg_roles WHERE rolname = 'gymflow_app')
    LOOP
        EXECUTE format('REVOKE %I FROM gymflow_app', parent_role);
    END LOOP;
    FOREACH table_name IN ARRAY ARRAY[
        'gyms', 'plans', 'members', 'users', 'classes', 'bookings',
        'checkins', 'chatbot_catalogs', 'audit_log'
    ] LOOP
        IF to_regclass(format('public.%I', table_name)) IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM PUBLIC', table_name);
            IF EXISTS (
                SELECT 1
                FROM pg_attribute
                WHERE attrelid = to_regclass(format('public.%I', table_name))
                    AND attname = 'id'
                    AND attnum > 0
                    AND NOT attisdropped
            ) THEN
                sequence_name := pg_get_serial_sequence(
                    format('public.%I', table_name), 'id');
            ELSE
                sequence_name := NULL;
            END IF;
            IF sequence_name IS NOT NULL THEN
                EXECUTE format('REVOKE ALL ON SEQUENCE %s FROM PUBLIC', sequence_name);
            END IF;
            FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
                    EXECUTE format(
                        'REVOKE ALL ON TABLE public.%I FROM %I', table_name, api_role);
                    IF sequence_name IS NOT NULL THEN
                        EXECUTE format(
                            'REVOKE ALL ON SEQUENCE %s FROM %I', sequence_name, api_role);
                    END IF;
                END IF;
            END LOOP;
        END IF;
    END LOOP;
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA gymflow FROM %I', api_role);
            EXECUTE format(
                'REVOKE ALL ON ALL TABLES IN SCHEMA gymflow FROM %I', api_role);
            EXECUTE format(
                'REVOKE ALL ON ALL SEQUENCES IN SCHEMA gymflow FROM %I', api_role);
        END IF;
    END LOOP;
END
$$;
REVOKE ALL ON ALL TABLES IN SCHEMA gymflow FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA gymflow FROM PUBLIC;
GRANT USAGE ON SCHEMA gymflow TO gymflow_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA gymflow TO gymflow_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA gymflow TO gymflow_app;
REVOKE INSERT, UPDATE, DELETE ON gymflow.schema_migrations FROM gymflow_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA gymflow
    REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA gymflow
    REVOKE ALL ON SEQUENCES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA gymflow
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO gymflow_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA gymflow
    GRANT USAGE, SELECT ON SEQUENCES TO gymflow_app;
