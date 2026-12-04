from django.apps import AppConfig
from django.db.backends.signals import connection_created


def _enforce_sqlite_foreign_keys(sender, connection, **kwargs):
    if connection.vendor == 'sqlite':
        with connection.cursor() as cursor:
            cursor.execute('PRAGMA foreign_keys = ON;')


class MasterDataConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'master_data'

    def ready(self):
        import master_data.signals  # noqa: F401
        connection_created.connect(
            _enforce_sqlite_foreign_keys,
            dispatch_uid='wea_enforce_sqlite_foreign_keys',
        )
