from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models


class Sample(models.Model):
    name = models.CharField(max_length=50)
    amount = models.IntegerField()
    owner = models.ForeignKey("auth.User", on_delete=models.CASCADE)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    readonly = models.IntegerField(editable=False, default=0)
    attachment = models.FileField(upload_to="files/")
    tags = models.ManyToManyField("auth.Group")
    event_date = models.DateField(null=True, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)


class Widget(models.Model):
    name = models.CharField(max_length=50)
    quantity = models.IntegerField()
    code = models.CharField(max_length=20, unique=True, null=True, blank=True)
    owner = models.ForeignKey("auth.User", on_delete=models.CASCADE, null=True, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)


class Membership(models.Model):
    crew = models.ForeignKey("tests.Crew", on_delete=models.CASCADE)
    member = models.ForeignKey("auth.User", on_delete=models.CASCADE)


class Crew(models.Model):
    name = models.CharField(max_length=50)
    members = models.ManyToManyField("auth.User", through=Membership)
    frozen_tags = models.ManyToManyField("auth.Group", editable=False, related_name="+")


class Team(models.Model):
    name = models.CharField(max_length=50)
    tags = models.ManyToManyField("auth.Group", blank=True)


class Photo(models.Model):
    caption = models.CharField(max_length=50)
    image = models.ImageField(upload_to="images/", null=True, blank=True)


class Order(models.Model):
    number = models.CharField(max_length=20)


class OrderLine(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE)
    sku = models.CharField(max_length=20)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    receipt = models.FileField(upload_to="receipts/", blank=True)


class OrderNote(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="+")
    text = models.CharField(max_length=200)


class OrderAudit(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, editable=False)
    text = models.CharField(max_length=200)


class PremiumOrder(Order):
    tier = models.CharField(max_length=20)


class OrderComment(models.Model):
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField()
    content_object = GenericForeignKey("content_type", "object_id")
    text = models.CharField(max_length=200)
