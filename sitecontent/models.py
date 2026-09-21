from django.db import models


class ContentEntry(models.Model):
    """Un texto (o lista de textos) de la landing pública, por idioma.

    `key` es la ruta con puntos dentro del diccionario de traducciones de la
    landing, p. ej. `hero.titleLine1`.
    """

    LANGUAGES = [('es', 'Español'), ('en', 'English')]

    language = models.CharField(max_length=5, choices=LANGUAGES)
    key = models.CharField(max_length=120)
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['language', 'id']
        constraints = [
            models.UniqueConstraint(fields=['language', 'key'], name='unique_content_key_per_language'),
        ]

    def __str__(self):
        return f'{self.language}:{self.key}'
