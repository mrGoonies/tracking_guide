from django.apps import AppConfig


class GuidesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'guides'

    def ready(self):
        # Habilita la lectura de fotos HEIC/HEIF de iPhone con Pillow.
        from pillow_heif import register_heif_opener
        register_heif_opener()
