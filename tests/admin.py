from django.contrib import admin

from tests.helpers import OrderAdmin
from tests.models import Order, Widget

admin.site.register(Widget)
admin.site.register(Order, OrderAdmin)
