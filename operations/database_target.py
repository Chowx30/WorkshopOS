from pathlib import Path

from django.core.management.base import CommandError
from django.db import DatabaseError, connections


def add_target_arguments(parser, *, required=True):
    parser.add_argument('--engine', required=required, choices=('postgresql', 'sqlite'))
    parser.add_argument('--name', required=required, help='Expected database name or absolute SQLite path.')
    parser.add_argument('--host', default='', help='Expected PostgreSQL host.')
    parser.add_argument('--port', default='', help='Expected PostgreSQL port.')
    parser.add_argument('--role', default='', help='Expected PostgreSQL login role from the connection panel.')
    parser.add_argument('--allow-remote', action='store_true', help='Explicitly permit the verified remote PostgreSQL target.')


def verify_target(*, engine, name, host, port, role, allow_remote):
    """Verify configuration and query server identity before permitting an operation."""
    connection = connections['default']
    config = connection.settings_dict
    if connection.vendor != engine:
        raise CommandError('Configured database engine does not match the explicit target.')
    try:
        if engine == 'sqlite':
            if host or port or role or allow_remote:
                raise CommandError('SQLite targets only accept an explicit database path.')
            if name == ':memory:':
                if config['NAME'] != name:
                    raise CommandError('Expected the isolated in-memory SQLite database.')
            elif not Path(name).is_absolute() or Path(config['NAME']).resolve() != Path(name).resolve():
                raise CommandError('Configured SQLite path does not match the explicit target.')
            with connection.cursor() as cursor:
                cursor.execute('PRAGMA database_list')
                main = next(row[2] for row in cursor.fetchall() if row[1] == 'main')
            if (name == ':memory:' and main) or (name != ':memory:' and Path(main).resolve() != Path(name).resolve()):
                raise CommandError('Connected SQLite database does not match the explicit target.')
            return
        local = host in {'127.0.0.1', '::1'}
        options = config['OPTIONS']
        if not host or not port or not role or (not local and not allow_remote):
            raise CommandError('Supply the exact PostgreSQL host, port and role. Remote operations require --allow-remote.')
        if (config['HOST'], str(config['PORT'] or 5432), config['NAME'], config['USER']) != (host, str(port), name, role):
            raise CommandError('Configured PostgreSQL connection does not match the explicit target.')
        if options.get('sslmode') != 'verify-full' or 'hostaddr' in options or 'service' in options:
            raise CommandError('Require a single PostgreSQL host with verified certificates (sslmode=verify-full).')
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_database(), session_user, host(inet_server_addr()), inet_server_port()')
            actual_name, actual_role, actual_address, actual_port = cursor.fetchone()
            expected_role = role.rsplit('.', 1)[0] if host.endswith('.pooler.supabase.com') else role
            if actual_name != name or actual_role != expected_role or not connection.connection.pgconn.ssl_in_use:
                raise CommandError('Connected PostgreSQL identity or transport does not match the explicit target.')
            if local and (actual_address != host or str(actual_port) != str(port)):
                raise CommandError('Connected PostgreSQL server is not the selected loopback endpoint.')
    except DatabaseError:
        raise CommandError('Database target could not be verified. Check the endpoint, role and certificate.') from None
