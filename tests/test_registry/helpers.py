from django.db import models


class Alpha(models.Model):
    class Meta:
        abstract = True


class Beta(models.Model):
    class Meta:
        abstract = True
